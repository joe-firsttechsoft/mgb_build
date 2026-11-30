import requests
import pandas as pd
import io
import json
import os
import sys
import re

def remove_quotes_in_braces(content):
    """
    掃描全文，移除 {...} 內的雙引號。
    {} 內的 " 會讓 regex 切割區塊斷裂，需在解析前先移除。
    回傳 (fixed_content, removed_count)
    """
    result = []
    brace_depth = 0
    removed = 0
    for c in content:
        if c == '{':
            brace_depth += 1
            result.append(c)
        elif c == '}':
            if brace_depth > 0:
                brace_depth -= 1
            result.append(c)
        elif c == '"' and brace_depth > 0:
            removed += 1  # {} 內的 " 直接略過
        else:
            result.append(c)
    return ''.join(result), removed


def validate_and_fix_script(content):
    """
    驗證並自動修正更新版號 script 格式。
    - {} 內的 " 自動移除（並給 warning）
    - 無法自動修正的問題才回報錯誤

    回傳 (fixed_content, warnings, errors)
    """
    warnings = []
    errors   = []

    # 前置處理：移除 {} 內的 "（避免 regex 把區塊切斷）
    content, removed_count = remove_quotes_in_braces(content)
    if removed_count > 0:
        warnings.append(f'內容中偵測到 {removed_count} 個在 {{}} 內的雙引號，已自動移除')

    # 無法自動修正：雙引號數量為奇數
    quote_count = content.count('"')
    if quote_count == 0:
        errors.append('找不到任何雙引號，內容格式不正確')
        return content, warnings, errors
    if quote_count % 2 != 0:
        errors.append(f'雙引號數量為奇數（共 {quote_count} 個），可能有未配對的引號')
        return content, warnings, errors

    # 逐區塊檢查
    block_index = [0]

    def fix_block(match):
        i = block_index[0] = block_index[0] + 1
        block = match.group(1)

        if '{' not in block or '}' not in block:
            errors.append(f'第 {i} 個區塊缺少 {{}}，無法解析：{block[:60]}')

        return match.group(0)

    fixed = re.sub(r'"(.*?)"', fix_block, content, flags=re.DOTALL)
    return fixed, warnings, errors

# =============================================
# 設定
# =============================================
SHARE_URL = "https://syscomo365-my.sharepoint.com/:x:/g/personal/824304_syscom_com_tw/IQAniQVtGImOSYhJ7EIBbKDSAXSZhyvoNhOxaDirzjT9JXk?rtime=IAjiXU9l3kg"
SHEET_NAME = "SIT UAT待過版"

# branch type → A 欄搜尋關鍵字（list，依序讀取後合併寫入）
BRANCH_KEYWORD = {
    "1-3_SIT": ["P1-2 SIT", "P1-3 SIT"],
    "2-1_SIT": ["P2-1 SIT"],
    "2-2_SIT": ["P2-2 SIT"],
}
# 表格中途會被插入欄位（例如在 UAT 右側加 PROD），欄位位置不能寫死，
# 改用第 1 列的表頭文字（完全比對）找出欄位
HEADER_SERVICE = "服務"            # 服務/模組名稱
HEADER_JAR = "變更jar檔案"          # jar 檔名
# 「變更jar檔案」欄內填寫的 .sql 檔名（可帶路徑；以空白／換行／標點分隔，括號註記不算檔名的一部分）
SQL_NAME_RE = re.compile(r"[^\s,;:、，；：()（）「」【】]+\.sql(?![A-Za-z0-9_])", re.IGNORECASE)
HEADER_SCRIPT = "更新版號Script"    # 更新版號 Script / release note

def find_columns(df):
    """從第 1 列表頭找出三個欄位的位置（0-indexed）；找不到或重複就直接結束，不猜。"""
    header = df.iloc[0].astype(str).str.strip()
    cols = {}
    for name in (HEADER_SERVICE, HEADER_JAR, HEADER_SCRIPT):
        found = header[header == name].index.tolist()
        if len(found) != 1:
            print(f"❌ 第 1 列表頭找到 {len(found)} 個「{name}」（應該剛好 1 個），"
                  f"表格欄位可能被改名或調整，請確認 SharePoint「{SHEET_NAME}」表頭")
            sys.exit(1)
        cols[name] = found[0]
    print(f"    欄位位置：{HEADER_SERVICE}=第 {cols[HEADER_SERVICE] + 1} 欄、"
          f"{HEADER_JAR}=第 {cols[HEADER_JAR] + 1} 欄、{HEADER_SCRIPT}=第 {cols[HEADER_SCRIPT] + 1} 欄")
    return cols

# branch type → (SIT 起始關鍵字, UAT 結束關鍵字) 的列範圍定義
# 取得範圍：A 欄 == SIT 關鍵字 的列（含）→ A 欄 == UAT 關鍵字 的列（不含）
BRANCH_MODULE_RANGES = {
    "1-3_SIT": [
        ("P1-2 SIT", "P1-2 UAT"),
        ("P1-3 SIT", "P1-3 UAT"),
    ],
    "2-1_SIT": [
        ("P2-1 SIT", "P2-1 UAT"),
    ],
    "2-2_SIT": [
        ("P2-2 SIT", "P2-2 UAT"),
    ],
}

def read_module_data(file_bytes, branch_type):
    """
    從 SIT UAT待過版 sheet 讀取「服務」欄和「變更jar檔案」欄。
    依分支對應的列範圍（SIT 起始列含、UAT 結束列不含）篩選後去重回傳。
    """
    if branch_type not in BRANCH_MODULE_RANGES:
        return {"services": [], "batch_jars": [], "sql_files": []}

    df = pd.read_excel(io.BytesIO(file_bytes), sheet_name=SHEET_NAME, header=None)
    cols = find_columns(df)
    col_service, col_jar = cols[HEADER_SERVICE], cols[HEADER_JAR]
    col_a = df.iloc[:, 0].astype(str).str.strip()

    services_raw = []
    batch_jars_raw = []
    sql_by_row = []  # (列號, 檔名)：SQL 要依清單順序執行，不可去重

    for start_kw, end_kw in BRANCH_MODULE_RANGES[branch_type]:
        start_matches = col_a[col_a == start_kw].index.tolist()
        end_matches   = col_a[col_a == end_kw].index.tolist()

        if not start_matches:
            print(f"⚠️  找不到「{start_kw}」列，略過此範圍")
            continue
        start_row = start_matches[0]

        # 取第一個在 start_row 之後的 end_kw 列
        end_candidates = [r for r in end_matches if r > start_row]
        if not end_candidates:
            print(f"⚠️  找不到「{end_kw}」在「{start_kw}」之後的列，略過此範圍")
            continue
        end_row = end_candidates[0]

        print(f"    [{start_kw}] 第 {start_row + 1} 列 → [{end_kw}] 第 {end_row + 1} 列（不含）")

        for idx in range(start_row, end_row):
            h_val = str(df.iloc[idx, col_service]).strip()
            i_val = str(df.iloc[idx, col_jar]).strip()
            if h_val and h_val.lower() != 'nan':
                for part in h_val.splitlines():
                    part = part.strip().lower()
                    if part:
                        services_raw.append(part)
            if i_val and i_val.lower() != 'nan':
                sql_by_row.extend((idx, name) for name in SQL_NAME_RE.findall(i_val))
                for part in i_val.splitlines():
                    part = part.strip()
                    if part:
                        batch_jars_raw.append(part)

    # 去重（保留順序）
    seen = set()
    services  = [s for s in services_raw  if not (s in seen or seen.add(s))]
    seen = set()
    batch_jars = [j for j in batch_jars_raw if not (j in seen or seen.add(j))]

    # 多個範圍合併時，仍依清單由上到下排列（同一列依填寫順序）
    sql_files = [name for _row, name in sorted(sql_by_row, key=lambda x: x[0])]

    return {"services": services, "batch_jars": batch_jars, "sql_files": sql_files}

def fetch_excel():
    """從 SharePoint 下載 Excel"""
    download_url = SHARE_URL + "&download=1"
    response = requests.get(download_url)
    response.raise_for_status()
    return response.content

def read_script(file_bytes, branch_type):
    """搜尋 A 欄找到各關鍵字的列，讀取「更新版號Script」欄文字後合併回傳"""
    keywords = BRANCH_KEYWORD[branch_type]
    df = pd.read_excel(io.BytesIO(file_bytes), sheet_name=SHEET_NAME, header=None)
    col_script = find_columns(df)[HEADER_SCRIPT]
    col_a = df.iloc[:, 0].astype(str).str.strip()

    scripts = []
    for keyword in keywords:
        matched = col_a[col_a == keyword]
        if matched.empty:
            print(f"❌ 在 A 欄找不到「{keyword}」")
            return ""
        row = matched.index[0]
        print(f"    找到「{keyword}」於第 {row + 1} 列")
        value = df.iloc[row, col_script]
        text = str(value).strip() if pd.notna(value) else ""
        if text:
            scripts.append(text)

    return "\n".join(scripts)

def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("1-3_SIT", "2-1_SIT", "2-2_SIT"):
        print("用法：python3 fetch_release_script.py 1-3_SIT|2-1_SIT|2-2_SIT")
        sys.exit(1)

    branch_type = sys.argv[1]
    output_file = os.environ.get("RELEASE_NOTE_INPUT", "ReleaseNoteUpdateData.txt")

    print(f"    下載 Excel...")
    file_bytes = fetch_excel()

    print(f"    讀取 {branch_type} 更新版號 script...")
    script = read_script(file_bytes, branch_type)

    if not script:
        print(f"❌ 錯誤：{branch_type} 欄位內容為空")
        sys.exit(1)

    # 格式驗證與自動修正
    script, warnings, errors = validate_and_fix_script(script)

    if warnings:
        print("\n🔧 已自動修正以下問題：")
        for w in warnings:
            print(f"  ⚠️  {w}")

    if errors:
        print("\n❌ 以下問題無法自動修正，請修正 Excel 後重新執行：")
        for err in errors:
            print(f"  {err}")
        sys.exit(1)

    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(script)
    print(f"✅ 已寫入 {output_file}：")
    print(script)

    # 讀取 I / J 欄模組資料並輸出 BuildModuleData.json
    print(f"\n    讀取 {branch_type} 模組清單（I / J 欄）...")
    module_data = read_module_data(file_bytes, branch_type)
    print(f"    服務：{module_data['services']}")
    print(f"    Batch JAR：{module_data['batch_jars']}")
    print(f"    SQL：{module_data['sql_files']}")

    module_output_file = os.path.join(os.path.dirname(os.path.abspath(output_file)), "BuildModuleData.json")
    with open(module_output_file, 'w', encoding='utf-8') as f:
        json.dump(module_data, f, ensure_ascii=False, indent=2)
    print(f"✅ 已寫入 {module_output_file}")

if __name__ == "__main__":
    main()
