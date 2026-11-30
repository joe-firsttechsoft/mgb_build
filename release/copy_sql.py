"""依過版清單「變更jar檔案」欄填寫的 .sql，從專案 repo 的 sql/<yyyyMMdd>/ 依清單順序複製成 <序號>.<原檔名>。
規則比照 MGB_UAT_PS 的 generateReleaseXlsx.py。

用法：python3 copy_sql.py <BuildModuleData.json> <專案 repo 根目錄> <輸出資料夾>
結束碼：0 = 全部複製完成（或清單沒有 SQL）；2 = 有檔案找不到／無法判斷（CI 上只記警告，結束碼仍為 0）
"""
import json
import os
import re
import sys
from collections import Counter

IN_CI = os.environ.get("TF_BUILD", "").lower() == "true"
SQL_PATH_RE = re.compile(r"sql/\d{8}/[^/]+\.sql", re.IGNORECASE)


def warn(message):
    print(f"##vso[task.logissue type=warning]{message}" if IN_CI else f"⚠️  {message}")


def sql_file_index(repo_dir):
    """repo 根目錄（與 source/ 同層）sql/<yyyyMMdd>/ 下的 .sql：[(相對路徑, 完整路徑), ...]"""
    index = []
    for root, _dirs, files in os.walk(os.path.join(repo_dir, "sql")):
        for f in files:
            full = os.path.join(root, f)
            rel = os.path.relpath(full, repo_dir).replace(os.sep, "/")
            if SQL_PATH_RE.fullmatch(rel):
                index.append((rel, full))
    return sorted(index)


def find_sql_file(name, index, nth, total):
    """依檔名（不分大小寫；有填路徑時需路徑結尾相符）找 .sql，回傳 (相對路徑, 完整路徑)。
    多個日期資料夾有同名檔案時：清單填寫次數（total）與檔案數相同 → 依清單順序對應日期由舊到新（nth 從 0 起）；
    否則無法判斷。找不到或無法判斷時印警告並回傳 None。"""
    want = "/" + name.replace("\\", "/").lstrip("./").lower()
    hits = [(rel, full) for rel, full in index if ("/" + rel.lower()).endswith(want)]
    if not hits:
        warn(f"sql/<日期>/ 下找不到過版清單填寫的 SQL 檔案：{name}，請人工放入")
        return None
    if len(hits) == 1:
        return hits[0]
    if len(hits) != total:
        paths = "、".join(rel for rel, _full in hits)
        warn(f"{name} 在清單填寫 {total} 次、同名檔案有 {len(hits)} 個（{paths}），無法判斷對應關係，未複製；"
             "請於清單填寫路徑或人工放入")
        return None
    print(f"ℹ️  {name} 第 {nth + 1} 次填寫 → {hits[nth][0]}（依日期順序對應，請確認）")
    return hits[nth]


def copy_sql_files(names, repo_dir, out_dir):
    """names: 依清單順序排列的檔名（重複填寫逐次列出）。回傳 (已複製的新檔名, 未複製的新檔名)。
    找不到的檔案保留序號、不產生檔案。"""
    index = sql_file_index(repo_dir)
    totals = Counter(n.lower() for n in names)
    nths = Counter()
    copied, missing = [], []
    for seq, name in enumerate(names, 1):
        key = name.lower()
        found = find_sql_file(name, index, nths[key], totals[key])
        nths[key] += 1
        if not found:
            missing.append(f"{seq}.{name.replace(chr(92), '/').rsplit('/', 1)[-1]}")
            continue
        rel, full = found
        target = f"{seq}.{rel.rsplit('/', 1)[-1]}"
        os.makedirs(out_dir, exist_ok=True)
        with open(full, "rb") as src, open(os.path.join(out_dir, target), "wb") as dst:
            dst.write(src.read())
        print(f"[sql]  複製：{rel} → {target}")
        copied.append(target)
    return copied, missing


def main():
    if len(sys.argv) != 4:
        print(__doc__)
        return 1
    sys.stdout.reconfigure(encoding="utf-8")
    data_file, repo_dir, out_dir = sys.argv[1:]
    if not os.path.isfile(data_file):
        warn(f"找不到 {data_file}，無法得知過版清單的 SQL，未複製任何 SQL 檔")
        return 0 if IN_CI else 2
    with open(data_file, encoding="utf-8-sig") as fh:
        data = json.load(fh)
    if "sql_files" not in data:
        warn(f"{data_file} 沒有 SQL 清單（舊版產出），請重新下載過版清單")
        return 0 if IN_CI else 2
    if not data["sql_files"]:
        print("過版清單沒有填寫 .sql 檔案，略過")
        return 0
    copied, missing = copy_sql_files(data["sql_files"], repo_dir, out_dir)
    print(f"SQL：已複製 {len(copied)} 個到 {out_dir}" + (f"，未複製：{'、'.join(missing)}" if missing else ""))
    if copied and IN_CI:
        print("##vso[task.setvariable variable=HAS_SQL]true")
    return 2 if missing and not IN_CI else 0


if __name__ == "__main__":
    sys.exit(main())
