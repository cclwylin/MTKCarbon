#!/usr/bin/env python3
"""Build a standalone Traditional Chinese report from tests/rdc/verify.py output.

python3 tests/rdc/gallery.py RESULTS reports/rdc.html
"""

import argparse
import json
from base64 import b64encode
from hashlib import sha256
from html import escape
from io import BytesIO
from pathlib import Path

from PIL import Image

SIZE = 160, 90
BYTES = 160 * 90 * 4
COUNT = 6


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def card(name, pixels, expected_hash, delta=None):
    require(len(pixels) == BYTES and digest(pixels) == expected_hash, f"{name} RGBA mismatch")
    buf = BytesIO()
    Image.frombytes("RGBA", SIZE, pixels).save(buf, format="PNG", optimize=True)
    image = b64encode(buf.getvalue()).decode("ascii")
    if delta is None:
        label, style = "原生基準", "base"
    else:
        label = f"差異 {delta['bits']:,} 位元"
        style = "bad" if delta["bits"] else "good"
    return f"""<figure>
    <figcaption><strong>{name}</strong><span class="{style}">{label}</span></figcaption>
    <img width="160" height="90" src="data:image/png;base64,{image}" alt="{name} 畫面">
    <code title="RGBA8 SHA-256">{expected_hash}</code></figure>"""


def panel(work, record, frame, operation, reference):
    cut = operation == "trim"
    ids = [1, 2] if cut else [0, 1, 2, 3]
    xy = [[20 + 40 * i, 30 + 6 * ((frame + 2 * i) % 6)] for i in ids]
    events = [8 + 2 * i for i in ids]
    trace = work / f"{operation}_{frame}/output.pvrcbn"
    require(
        record["source"] == f"all_frame{frame}.rdc"
        and record["local_frame"] == 0
        and record["draws"] == ids
        and record["source_draw_events"] == events
        and record["source_present_event"] == 18
        and record["submitted_draw_positions"] == xy
        and record["output"] == str(trace.relative_to(work))
        and record["bytes"] == trace.stat().st_size
        and record["sha256"] == digest(trace.read_bytes()),
        f"{operation} frame {frame} evidence mismatch",
    )
    with Image.open(trace.parent / "pvr_0.png") as im:
        require(im.mode == "RGBA" and im.size == SIZE, "unexpected PVR readback format")
        pvr = im.tobytes()
    cards = [card("原生程式", reference, record["native_rgba8_sha256"])]
    bit_counts = []
    for key, name, pixels in [
        ("mtk", "MTKCarbon", (trace.parent / "mtk.rgba").read_bytes()),
        ("pvr", "PVRCarbon", pvr),
    ]:
        player = record["players"][key]
        delta = bytes(a ^ b for a, b in zip(reference, pixels, strict=True))
        metrics = {
            "bits": sum(v.bit_count() for v in delta),
            "bytes": len(delta) - delta.count(0),
            "pixels": sum(bool(v) for v in memoryview(delta).cast("I")),
            "alpha_bytes": sum(bool(v) for v in delta[3::4]),
        }
        require(metrics == player["difference"], f"{name} inconsistent difference report")
        bit_counts.append(metrics["bits"])
        cards.append(card(name, pixels, player["sha256"], metrics))
    require(record["passed"] == (sum(bit_counts) == 0), "inconsistent verdict")
    title = "保留繪製 1–2" if cut else "完整轉換"
    action = "trim" if cut else "convert"
    event_ids = "、".join(map(str, events))
    return (
        f"""<section class="{action}">
    <div class="row"><h2>{title}</h2><b>提交 {len(xy)} 次繪製</b>
    <span>RenderDoc 事件 {event_ids}</span></div>
    <div class="grid">{"".join(cards)}</div></section>""",
        bit_counts,
    )


def generate(work):
    report = json.loads((work / "rdc.json").read_text())
    cases = {(r["animation_frame"], r["operation"]): r for r in report["checks"]}
    require(len(cases) == len(report["checks"]) == 2 * COUNT, "expected twelve distinct cases")
    native = {
        op: (work / file).read_bytes()
        for op, file in (("convert", "native.rgba"), ("trim", "control.rgba"))
    }
    for data in native.values():
        require(len(data) == BYTES * COUNT, "expected six complete native frames")
    sections, buttons, differences = [], [], []
    for i in range(COUNT):
        rows, bits = [], []
        for op in ("convert", "trim"):
            record = cases[i, op]
            reference = native[op][i * BYTES : (i + 1) * BYTES]
            require(
                record["source_rgba8_sha256"]
                == digest(native["convert"][i * BYTES : (i + 1) * BYTES]),
                "source mismatch",
            )
            markup, counts = panel(work, record, i, op, reference)
            rows.append(markup)
            bits.extend(counts)
        differences.extend(bits)
        status = ' class="failed"' if any(bits) else ""
        buttons.append(f'<button data-index="{i}"{status} aria-controls="frame-{i}">幀 {i}</button>')
        sections.append(f"""<article id="frame-{i}">
        <div class="file">all_frame{i}.rdc <span>呈現事件 18 · 160 × 90 RGBA8</span></div>
        {"".join(rows)}</article>""")
    passed = not any(differences)
    require(report["passed"] == passed, "inconsistent overall verdict")
    html = (
        PAGE.replace("{{sections}}", "".join(sections))
        .replace("{{buttons}}", "".join(buttons))
        .replace("{{version}}", escape(report["renderdoc"]))
        .replace("{{matches}}", str(differences.count(0)))
        .replace("{{total}}", f"{sum(differences):,}")
        .replace("{{tone}}", "good" if passed else "bad")
    )
    return html, passed


PAGE = """<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RenderDoc｜六幀風箏場景比對</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f3f6f8;color:#172b3e;font:15px/1.55 system-ui,sans-serif}
main{max-width:1140px;margin:auto;padding:28px 24px}
header,nav,.row,figcaption,.file{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header,figcaption,.file{justify-content:space-between}
small{font-weight:700;letter-spacing:.06em;color:#285f79}
h1,h2,p,figure{margin:0}
h1{font-size:clamp(22px,3.7vw,32px);letter-spacing:-.03em}
h2{font-size:18px;padding-left:10px;border-left:4px solid #1266a6}
.trim h2{border-color:#b56714}
.good{color:#08674c}.bad,.failed{color:#b51b33}
aside{text-align:right;font-weight:600}
aside strong{display:block;font-size:21px}
nav{gap:6px;margin:18px 0 14px;display:none}
.ready nav{display:flex}
button{font:inherit;font-size:14px;font-weight:600;color:#21485f;background:white;
 border:1px solid #cbd7df;border-radius:7px;padding:7px 15px;cursor:pointer}
button:hover{border-color:#285f79}
button[aria-current=true]{color:white;background:#164562;border-color:#164562}
button.failed{box-shadow:inset 0 -3px #d32b47}
button:focus-visible{outline:3px solid #db8b2a}
nav span{margin-left:auto}
.file,footer,nav span,.row span,.base{color:#516779;font-size:13px}
.file{font:14px ui-monospace,monospace;margin:5px 0 10px}
section{background:white;border:1px solid #d9e2ea;border-radius:12px;padding:16px;margin-bottom:14px}
.row{margin-bottom:12px}.row b{font-size:14px}.row span{margin-left:auto}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}
figcaption{font-size:14px;margin-bottom:6px}
figcaption span{font-weight:600;font-size:13px}
img{display:block;width:100%;height:auto;image-rendering:pixelated}
code{display:block;overflow-wrap:anywhere;color:#40576a;font:12px/1.4 ui-monospace,monospace;
 margin-top:7px;user-select:all}
footer p+p{margin-top:5px}
@media(max-width:760px){
 main{padding:15px}aside{text-align:left}nav span{display:none}
 .grid{grid-template-columns:1fr}.row span{margin-left:0}button{padding:6px 10px}
 figure{max-width:460px;width:100%;margin:auto}
}
@media print{nav,.ready nav{display:none}article[hidden]{display:block}article{break-after:page}}
</style></head>
<body><main><header><div><small>MTKCarbon · RenderDoc {{version}} · Vulkan</small>
<h1>風箏場景逐幀比對</h1></div>
<aside class="{{tone}}"><strong>{{matches}} / 24 次回放相符</strong>合計差異 {{total}} 位元</aside></header>
<nav aria-label="選擇動畫幀">{{buttons}}<span>用 ← → 鍵切換</span></nav>
<div aria-live="polite">{{sections}}</div>
<footer><p>每份 .rdc 只含一幀，在檔案內編號為 0。完整轉換保留四個圖案，裁切後只保留中間兩個。繪製編號從 0 起算，繪製 1、2 對應 RenderDoc 事件 10、12。</p>
<p>每列的原生基準來自程式直接執行相同的繪製範圍。差異逐位元比對該列基準，含 alpha。圖下列出原始 160 × 90 RGBA8 資料的 SHA-256，點選即可選取整段雜湊值。</p>
<p>指令數依 PVRCarbonToTxt 解析的實際提交順序核對。完整轉換使用 RenderDoc Vulkan 重播，裁切另使用 GFXReconstruct。</p></footer>
</main>
<script>
const tabs = [...document.querySelectorAll('button[data-index]')];
const articles = [...document.querySelectorAll('article')];
let selected = 0;
function show(index) {
  selected = (index + tabs.length) % tabs.length;
  tabs.forEach((tab, i) => tab.setAttribute('aria-current', String(i === selected)));
  articles.forEach((item, i) => item.hidden = i !== selected);
}
tabs.forEach((tab, i) => tab.addEventListener('click', () => show(i)));
document.addEventListener('keydown', e => {
  if (e.altKey || e.ctrlKey || e.metaKey || !['ArrowLeft','ArrowRight'].includes(e.key)) return;
  e.preventDefault();
  show(selected + (e.key === 'ArrowLeft' ? -1 : 1));
  tabs[selected].focus();
});
show(0);
document.body.classList.add('ready');
</script></body></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    html, passed = generate(args.results.resolve())
    args.output.write_text(html, encoding="utf-8")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
