"""
比對這次 build 打出的第三方 jar 和「上次上版的清單」，把新增/內容變更的 jar 複製出來。

用法：
    python3 compare_dependencies.py <assembly目錄> <repo根目錄> <fep-app目錄> [--update] [--since <epoch秒>]

  - 資料來源是 <assembly目錄>/<模組>-dependencies.tar.gz（實際打包結果，含間接依賴與 fep-lib/lib）
  - 基準清單是 <repo根目錄>/source/fep-dependency-manifest/dependencies.txt，每行「sha256  檔名」，
    代表主機上各模組共用的 fep-app/dependencies/ 應有的全部 jar
  - 清單裡沒有的 (檔名, 內容) → 複製到 <fep-app目錄>/dependencies/，差異寫到 <fep-app目錄>/dependencies-diff.txt
  - 只找新增與內容變更，不判斷移除：執行 jar 的 Class-Path 逐一列出檔名，主機上的舊版 jar 不會被載入
  - --update：把這次新增/變更的補進基準清單（正式上版時才用），不刪除沒 build 到的模組的 jar
  - --since：只看這個時間之後產生的壓縮檔，避免比到輸出目錄裡上次 build 殘留的舊檔

pipeline（ci/）和 mgbfep_build（release/）各放一份相同內容的檔案，修改時要兩邊一起改。
"""
import argparse
import hashlib
import sys
import tarfile
from pathlib import Path

SUFFIX = "-dependencies.tar.gz"
MANIFEST = Path("source") / "fep-dependency-manifest" / "dependencies.txt"
# fep-web 以 war 部署，依賴包在 war 裡，不需要另外複製到主機的 dependencies/
SKIP_MODULES = {"fep-web"}


def read_archive(path):
    """回傳 {(jar檔名, sha256): 內容}"""
    jars = {}
    with tarfile.open(path, "r:gz") as tar:
        for member in tar:
            parts = Path(member.name).parts
            if member.isfile() and len(parts) >= 2 and parts[-2] == "dependencies" and parts[-1].endswith(".jar"):
                data = tar.extractfile(member).read()
                jars[(parts[-1], hashlib.sha256(data).hexdigest())] = data
    return jars


def read_manifest(path):
    """回傳 {(jar檔名, sha256)}；同一檔名可能有多種內容"""
    result = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            digest, name = line.split(None, 1)
            result.add((name.strip(), digest))
    return result


def write_manifest(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(f"{digest}  {name}\n" for name, digest in sorted(entries))
    path.write_bytes(text.encode("utf-8"))  # 固定 LF，避免不同平台產生整份差異


def warn(message):
    print(f"##vso[task.logissue type=warning]{message}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("assembly_dir", type=Path)
    parser.add_argument("repo_root", type=Path)
    parser.add_argument("fep_app_dir", type=Path)
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--since", type=float, default=0)
    args = parser.parse_args()

    archives = {}
    for path in sorted(args.assembly_dir.glob(f"*{SUFFIX}")):
        module = path.name[: -len(SUFFIX)]
        if module not in SKIP_MODULES and path.stat().st_mtime >= args.since:
            archives[module] = path

    if not archives:
        print("這次沒有產出任何 dependencies 壓縮檔，略過比對")
        return 0

    built = {}   # (檔名, sha256) → 內容
    users = {}   # (檔名, sha256) → 使用它的模組
    for module, path in archives.items():
        for key, data in read_archive(path).items():
            built[key] = data
            users.setdefault(key, []).append(module)

    manifest = args.repo_root / MANIFEST

    if not manifest.is_file():
        warn(f"沒有 dependencies 基準清單：{MANIFEST.as_posix()}")
        if args.update:
            write_manifest(manifest, built)
            print(f"已建立基準清單（{len(built)} 行）")
        return 0

    base = read_manifest(manifest)
    base_names = {name for name, _ in base}
    new = sorted(set(built) - base)
    new_names = {name for name, _ in new}

    print(f"本次 build 的模組：{', '.join(archives)}")
    if not new:
        print("沒有新增或內容變更的 jar")
        return 0

    added = new_names - base_names
    report = [f"新增 {len(added)}、內容變更 {len(new_names - added)}"]
    to_copy = {}
    for key in new:
        name = key[0]
        mark, note = ("+", "") if name in added else ("*", "（同檔名、內容不同）")
        report.append(f"  {mark} {name}{note}  [{', '.join(users[key])}]")
        to_copy.setdefault(name, built[key])
    for name in sorted(new_names):
        variants = sorted(key for key in built if key[0] == name)
        if len(variants) > 1:
            report.append(f"  ! {name} 這次有 {len(variants)} 種內容，共用目錄只能放一個，請確認要部署哪一個：")
            report += [f"      {key[1][:12]}  {', '.join(users[key])}" for key in variants]
            warn(f"{name} 有多種內容，詳見 dependencies-diff.txt")

    target = args.fep_app_dir / "dependencies"
    target.mkdir(parents=True, exist_ok=True)
    for name, data in to_copy.items():
        (target / name).write_bytes(data)
    report.append(f"已複製 {len(to_copy)} 個 jar 到 dependencies/")
    text = "\n".join(report) + "\n"
    (args.fep_app_dir / "dependencies-diff.txt").write_text(text, encoding="utf-8")
    print(text, end="")

    if args.update:
        # 有新內容的檔名換成這次的版本，其餘照舊
        entries = {key for key in base if key[0] not in new_names}
        entries |= {key for key in built if key[0] in new_names}
        write_manifest(manifest, entries)
        print(f"已更新基準清單（{len(entries)} 行）")

    return 0


if __name__ == "__main__":
    sys.exit(main())
