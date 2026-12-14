"""차트 풀뷰 iframe 높이 맞춤(frame_fit.tnFitFrame) 런타임 — node 로 가짜 DOM 에서 실행."""
import json
import shutil
import subprocess

import pytest

from dashboard import frame_fit

_HARNESS = r"""
__SCRIPT__
function run(c) {
  const box = { dataset: { testid: "stElementContainer" }, style: {} };
  const fe = { parentElement: box, style: {}, getBoundingClientRect: () => ({ top: c.top }) };
  const main = {
    scrollTop: c.scroll || 0, clientHeight: c.vh - (c.inset || 0),
    getBoundingClientRect: () => ({top: c.inset || 0}),
    get scrollHeight() { return c.top + this.scrollTop + parseInt(fe.style.height || "0", 10) + c.below - (c.inset || 0); },
  };
  const pw = { innerHeight: c.vh, document: { querySelector: () => main } };
  globalThis.window = { frameElement: fe, parent: pw };
  const h = tnFitFrame();
  return { h, fe: fe.style.height, box: box.style.height, flex: box.style.flex };
}
console.log(JSON.stringify(__CASES__.map(run)));
"""


def _run(cases, tmp_path):
    js = _HARNESS.replace("__SCRIPT__", frame_fit.FIT_FRAME_JS).replace("__CASES__", json.dumps(cases))
    path = tmp_path / "fit.js"
    path.write_text(js, encoding="utf-8")
    out = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node 미설치 — 런타임 JS 검증 스킵")
def test_fit_fills_viewport_and_shrinks_streamlit_container(tmp_path):
    desk, trailer, terminal, narrow, scrolled = _run([
        {"vh": 805, "top": 105, "below": 0},
        {"vh": 805, "top": 105, "below": 24},    # 실시간 피더 같은 작은 꼬리 — 흡수
        {"vh": 805, "top": 150, "below": 600},   # 리플레이 터미널은 별도로 접근 가능
        {"vh": 844, "top": 511, "below": 0},
        {"vh": 720, "top": 85, "below": 56, "scroll": 32, "inset": 20},
    ], tmp_path)
    assert desk == {"h": 700, "fe": "700px", "box": "700px", "flex": "0 0 700px"}
    assert trailer["h"] == 805 - 105 - 24
    assert terminal["h"] == 805 - 150
    assert narrow["h"] == 844 - 511
    assert scrolled["h"] == 720 - 85 - 32 - 56
