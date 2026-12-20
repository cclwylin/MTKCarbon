"""Check independently retained measurements and index per-case Vulkan cross-tests.

The group samples, readback suites and compatibility experiments overlap.
A failure in one run cannot be cleared by a successful duplicate in a different report.
"""

from collections import Counter, defaultdict
import csv
import gzip
import io
import json
from pathlib import Path

REPORT = Path(__file__).resolve().parents[1] / "reports"
DIRECTIONS = ("pvr_to_mtk", "mtk_to_pvr")


def load(stem):
    return json.loads((REPORT / (stem + ".json")).read_text())


def require(ok, item):
    if not ok:
        raise ValueError(f"contradictory evidence: {item}")


def index():
    complete = defaultdict(list)
    support = {}
    primary = {}
    for stem in ["vk-groups", "vk-additional"]:
        for group in load(stem):
            name = group["group"]
            require(support.setdefault(name, group["total"]) == group["total"], name)
            for row in group["results"]:
                case = row["case"]
                require(case.startswith("dEQP-VK." + name + ".") and case not in primary, case)
                primary[case] = row
                if row["status"] in ("pass", "failed"):
                    complete[case].append((stem, *probe(row)))
                else:
                    require(not any(k in row for k in DIRECTIONS), case)

    assisted = {}
    for row in load("binding-model"):
        case = row["case"]
        complete[case].append(("binding-model", *probe(row)))
        a = row["assisted"]
        require(
            a["assisted_only"]
            and a["different_bits"] == 0
            and a["cases"] == [case]
            and set(a["sha256"].values()) == {row["native_sha256"]},
            case,
        )
        assisted[case] = "BDA"
    for row in load("as-relocate")["results"]:
        case = row["case"]
        require(
            row["assisted_match"]
            and row["assisted_sha256"]
            == row["native_sha256"]
            == row["capture_sha256"]
            == primary[case]["native_sha256"],
            case,
        )
        if not row["unassisted_mtk_to_pvr"]:
            assisted[case] = "AS"

    for stem in [
        "deqp-batch1000",
        "deqp-cs",
        "deqp-cs-accumulate",
        "deqp-cs-expanded",
        "deqp-cs-extra",
        "deqp-cs-amber",
    ]:
        with (REPORT / (stem + ".csv")).open() as f:
            for row in csv.DictReader(f):
                case = row["case"]
                digests = [value for key, value in row.items() if key.endswith("_sha256")]
                require(
                    row["passed"] == "True"
                    and row["native_match"] == "True"
                    and len(digests) == 5
                    and len(set(digests)) == 1
                    and len(digests[0]) == 64
                    and all(row[d + "_bits"] == "0" for d in DIRECTIONS),
                    case,
                )
                complete[case].append((stem, True, True))

    for stem in ["deqp-fill", "deqp-copy", "deqp-regions"]:
        transfers = defaultdict(set)
        for row in load(stem)["results"]:
            case = row["case"]
            if stem == "deqp-fill":
                case = "dEQP-VK.api.fill_and_update_buffer." + case
            require(
                row["passed"]
                and row["actual_bytes"] == row["expected_bytes"]
                and row["expected_sha256"] == row["actual_sha256"],
                case,
            )
            transfers[case].add(row["direction"])
        for case, tested in transfers.items():
            require(tested == {"MTKCarbon_to_PVRCarbon", "PVRCarbon_to_MTKCarbon"}, case)
            complete[case].append((stem, True, True))

    vk = {
        k: dict(group=k, catalog=v, compared=0, pvr_to_mtk=0, mtk_to_pvr=0, both=0, assisted=0)
        for k, v in support.items()
    }
    stream = io.StringIO()
    out = csv.writer(stream, lineterminator="\n")
    out.writerow(("case", *DIRECTIONS, "assisted_only", "reports"))
    for case, runs in sorted(complete.items()):
        name = case.split(".", 2)[1]
        a = all(run[1] for run in runs)
        b = all(run[2] for run in runs)
        extra = bool(assisted.get(case))
        require(not (a and b and extra), case)
        for field, value in [
            ("compared", 1),
            ("pvr_to_mtk", a),
            ("mtk_to_pvr", b),
            ("both", a and b),
            ("assisted", extra),
        ]:
            vk[name][field] += int(value)
        out.writerow((case, int(a), int(b), assisted.get(case, ""), ",".join(run[0] for run in runs)))
    (REPORT / "vk-by-case.csv.gz").write_bytes(gzip.compress(stream.getvalue().encode(), mtime=0))
    with (REPORT / "vk-summary.csv").open("w") as f:
        writer = csv.DictWriter(f, fieldnames=list(next(iter(vk.values()))), lineterminator="\n")
        writer.writeheader()
        writer.writerows(vk.values())
    return list(vk.values()), primary


def probe(row):
    require(row["native"] == "Pass" and row["readbacks"] > 0, row["case"])
    matches = []
    for d in DIRECTIONS:
        r = row[d]
        hashes = (row["native_sha256"], r.get("capture_sha256"), r.get("replay_sha256"))
        require(r["match"] == (len(set(hashes)) == 1 and not r.get("error")), row["case"])
        matches.append(r["match"])
    require(all(matches) == (row["status"] == "pass"), row["case"])
    return matches


def main():
    vk, primary = index()
    summary = {key: sum(r[key] for r in vk) for key in vk[0] if key != "group"}
    ns = Counter(row["status"] for row in primary.values())
    directions = [sum(r.get(k, {}).get("match", False) for r in primary.values()) for k in DIRECTIONS]
    gl = load("gles-coverage")["totals"]
    with gzip.open(REPORT / "vk-screen.csv.gz", "rt") as f:
        samples = list(csv.DictReader(f))
        outcomes = Counter(r["native"] for r in samples)
        capable = {r["group"] for r in samples if r["native"] == "Pass"}
    verdicts = sum(outcomes[k] for k in ["Pass", "Fail", "NotSupported"])
    groups = sum(bool(r["both"]) for r in vk)
    unresolved = [r["group"] for r in vk if not r["compared"] and r["group"] in capable]
    md = f"""# MTKCarbon 分組驗證

[逐組互動報告](coverage.html) · [Vulkan 逐組 CSV](vk-summary.csv) · [Vulkan 逐案索引](vk-by-case.csv.gz) · [GLES 逐組 CSV](gles-coverage.csv)

## Vulkan

以包含全部資源的原版 `deqp-vk` 清單為準，共 {len(vk)} 個頂層群組、{summary["catalog"]:,} 個測例。所有群組均已抽測。以下三種統計有重疊，不能相加。

| 範圍 | 數量 | 判定 |
|---|---:|---|
| [原生能力檢查](vk-screen.md) | {len(samples):,} 個選取名稱 | {verdicts:,} 筆完整結果，{outcomes["Pass"]:,} 筆 Pass，{outcomes["NotSupported"]:,} 筆不支援，{outcomes["Fail"]} 筆 Fail。另有 {outcomes["Interrupted"]} 筆中斷、{outcomes["NotReached"]:,} 筆未啟動 |
| [每組前八例](vk-groups.json)與[追加案例](vk-additional.json) | {len(primary)} 個 | {ns["skip"]} 例跳過，{ns["no_readback"]} 例原生通過但無可比對讀回。可比對的 {ns["pass"] + ns["failed"]} 例中，原廠錄 → MTK 播 {directions[0]} 例相同，反向直接播放 {directions[1]} 例相同 |
| 合併原版 Vulkan 雙向證據 | {summary["compared"]:,} 個不同名稱 | 原廠錄 → MTK 播 {summary["pvr_to_mtk"]:,} 例相同，反向直接播放 {summary["mtk_to_pvr"]:,} 例相同。其中 {summary["both"]:,} 例雙向直接通過，另 {summary["assisted"]} 例需輔助 |

{len(capable)} 組曾有原生 Pass。{groups} 組至少一例有結果且雙向直接相同。原生有通過但此輪未取得可比對輸出的組別為 {", ".join(unresolved)}。未驗證的測例保留原始分類，不能用同組其他案例的通過結果推論。

合併範圍含分組抽測、[原版 blend](deqp-batch1000.json)、[計算著色器](deqp-cs.md)、[API 緩衝區](deqp.md) 和額外的裝置位址診斷。按 dEQP 全名去重，同名多次驗證必須每次都相同。讀回長度欄是否計入 SHA-256 依測試程式而異，因此不同套件透過各自的原始讀回驗證，沒有跨套件直接比較不同封裝的雜湊值。改編 SimpleDraw 不納入統計。

### 直接播放限制

- [提交前的位址檢查](address-pre-submit.json)在實際提交前停止原廠播放，保留未修改的 MTK 錄檔。六個緩衝區測例的 45 個指標欄位與兩個光線查詢測例的 1,000 個加速結構位址仍指向錄製時的位址，沒有一個指向播放時的配置。這八份診斷只用來定位問題，不列入播放成功。
- [光線查詢](../tests/as_relocate/README.md) 有 3 例需轉換。2 例重定位 `vkCmdUpdateBuffer` 內的加速結構位址，1 例將空 BLAS 改寫為零 primitive 的幾何。原廠錄製的 8 例均能由 MTKCarbon 直接播放。反向直接播放 5/8，套用[輔助處理](as-relocate.json)後整批 8/8。
- [緩衝區裝置位址](binding-model.md) 另驗證 6 例，與分組抽測重疊 1 例。反向直接播放均失敗，加入外部轉換層後[6 例相符](binding-model.json)。原廠工具自錄自播亦有失敗，未將問題歸因於單一元件。
- [裝置產生命令](dgc.json) 的部分原廠錄檔缺少 union 資料。播放器僅在範圍、型別和偏移可確定時還原，遇到歧義則報錯。

## OpenGL ES

GLES2、3、3.1 的清單共 {gl["catalog"]:,} 項，按大類下一層分成 {len(load("gles-coverage")["groups"])} 組。各組均有實際測試。[分組報告](gles-coverage.md)的 {gl["attempted"]} 個原生探測中，對 {gl["cross_attempts"]} 例嘗試錄放。{gl["no_reference"]} 例缺少原生參考讀回或觀測時未通過，其餘 {gl["cross_attempts"] - gl["no_reference"]} 例中有 {gl["both"]} 例雙向完全一致。[追加原生抽測](gles-screen.md)及[逾時、驅動差異與重測](gles-recheck.md)另列。

另有兩套完整的專項測試，與分組探測重疊。清屏與邊界框的 [41 例](gles-suite.md)每方向 562 張影像相符。GLES 3.1 `functional.compute.*` 的 [195 例](gles-ssbo.md)每方向 202 次讀回相符，包括間接派送和工作群組共用記憶體。一次測試可能沒有輸出或輸出多筆，測例數與影像／緩衝區數分開計算。
"""
    (REPORT / "coverage.md").write_text(md)
    print(summary, ns, directions)
    print("groups with direct cross checks", groups, "native without comparable output", unresolved)
    with (REPORT / "gles-coverage.csv").open() as f:
        gles = list(csv.DictReader(f))
    counts = defaultdict(Counter)
    for sample in samples:
        counts[sample["group"]][sample["native"]] += 1
    for row in vk:
        row["screen"] = dict(counts[row["group"]])
    data = json.dumps(
        dict(vk=vk, gles=gles, summary=summary, groups=groups, gl=gl),
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("<", r"\u003c")
    template = Path(__file__).with_name("coverage.html")
    (REPORT / "coverage.html").write_text(template.read_text().replace("@@DATA@@", data))


if __name__ == "__main__":
    main()
