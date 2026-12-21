"""@XDoGLine_Su.anm2 の実機検証と README 用使用例画像の生成（AviUtl2 v2.1.23 + AviUtl2-MCP）。"""
import base64
import io
import json
import queue
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import numpy as np
from PIL import Image

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
DEV = BUILD / "aviutl2_dev"
EXE = DEV / "aviutl2.exe"
MCP_EXE = DEV / "data/Plugin/AviUtl2-MCP/aviutl2-mcp.exe"
SAMPLE_JPG = BUILD / "sample_kyoto.jpg"
SAMPLE_PNG = BUILD / "sample_kyoto_800x534.png"
OUT_IMG = ROOT / "docs/images"
VERIFY = BUILD / "verify_out"
LOG_DIR = DEV / "data/Log"

W, H, FRAME, LENGTH = 800, 534, 10, 180
XDOG = "XDoG@XDoGLine_Su"
FDOG = "FDoG@XDoGLine_Su"
EXPECTED = {
    XDOG: ["線の太さ", "ぼかし比率k", "エッジ強調p", "しきい値", "ソフトさ", "しきい値方式", "白黒反転",
           "線の色", "背景", "背景色", "元画像と合成",
           "バイリニア間引き", "カーネル半径(σ倍)"],
    FDOG: ["線の太さ", "ぼかし比率k", "エッジ強調p", "しきい値", "ソフトさ", "しきい値方式", "白黒反転",
           "流れの滑らかさ", "線のつながり", "追跡ステップ", "線の色", "背景", "背景色", "元画像と合成",
           "バイリニア間引き", "流れ場を1/2解像度で計算", "カーネル半径(σ倍)"],
}
OVERLAY = [("エッジ強調p", "18"), ("しきい値", "0.45"), ("ソフトさ", "12"),
           ("線のつながり", "3.5"), ("背景", "元画像に重ねる")]
FDOG_DEFAULTS = [("エッジ強調p", "20"), ("しきい値", "0.55"), ("ソフトさ", "10"),
                 ("線のつながり", "3.0"), ("背景", "背景色(紙)")]
RED = (220, 30, 30)
LINE_RGB = np.array([0x1a, 0x1a, 0x1a], np.float64)


class MCP:
    def __init__(self):
        self.process = subprocess.Popen(
            [str(MCP_EXE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", text=True, bufsize=1,
        )
        self.input = self.process.stdin
        self.output = self.process.stdout
        self.responses = queue.Queue()
        self.serial = 0
        threading.Thread(target=self._read, daemon=True).start()
        self.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                    "clientInfo": {"name": "xdogline-verification", "version": "1"}})
        self.notify("notifications/initialized", {})

    def _read(self):
        for line in self.output:
            try:
                self.responses.put(json.loads(line))
            except json.JSONDecodeError:
                pass

    def notify(self, method, params):
        self.input.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n")
        self.input.flush()

    def request(self, method, params):
        self.serial += 1
        self.input.write(json.dumps({"jsonrpc": "2.0", "id": self.serial, "method": method, "params": params}) + "\n")
        self.input.flush()
        while True:
            result = self.responses.get(timeout=60)
            if result.get("id") == self.serial:
                if "error" in result:
                    raise RuntimeError(result["error"])
                return result["result"]

    def call(self, name, arguments=None):
        result = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        if result.get("isError"):
            raise RuntimeError(text_of(result))
        return result

    def data(self, name, arguments=None):
        return json.loads(text_of(self.call(name, arguments)))

    def context(self):
        ctx = self.data("get_context")["context"]
        return {key: ctx[key] for key in ("session_id", "generation", "scene_id")}

    def mutate(self, tool_name, **arguments):
        return self.data(tool_name, {**self.context(), **arguments})

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except Exception:
            self.process.kill()


def text_of(result):
    return "\n".join(part["text"] for part in result.get("content", []) if part["type"] == "text")


def launch():
    ps = f"$p = Start-Process -FilePath '{EXE}' -WorkingDirectory '{DEV}' -PassThru; $p.Id"
    out = subprocess.check_output(["powershell", "-NoProfile", "-Command", ps], text=True)
    return int(out.strip().splitlines()[-1])


def stop(pid):
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    deadline = time.time() + 5
    while time.time() < deadline:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        if str(pid) not in out:
            return True
        time.sleep(0.3)
    return False


def load_rgba(path):
    with Image.open(path) as im:
        mode, size = im.mode, im.size
        arr = np.asarray(im.convert("RGBA"), dtype=np.float64) / 255.0
    return mode, size, arr


def luma_stats(rgba):
    luma = rgba[..., 0] * 0.2126 + rgba[..., 1] * 0.7152 + rgba[..., 2] * 0.0722
    return {"mean": float(luma.mean()), "min": float(luma.min()),
            "max": float(luma.max()), "std": float(luma.std())}


def alpha_stats(rgba):
    alpha = rgba[..., 3]
    return {"min": float(alpha.min()), "max": float(alpha.max()), "mean": float(alpha.mean()),
            "transparent_ratio": float((alpha < 0.02).mean()), "opaque_ratio": float((alpha > 0.98).mean())}


def mae_rgb(a, b):
    return float(np.abs(a[..., :3] - b[..., :3]).mean())


def max_rgb(a, b):
    return float(np.abs(a[..., :3] - b[..., :3]).max())


def gradient_energy(rgb):
    luma = rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722
    return float(np.abs(np.diff(luma, axis=0)).mean() + np.abs(np.diff(luma, axis=1)).mean())


def image_info(shot):
    info = {k: v for k, v in shot.items() if k not in ("rgba", "rgb")}
    info["path"] = str(Path(shot["path"]).relative_to(ROOT))
    return info


def main():
    for path in (EXE, MCP_EXE, SAMPLE_JPG):
        if not path.exists():
            raise FileNotFoundError(path)
    VERIFY.mkdir(parents=True, exist_ok=True)
    OUT_IMG.mkdir(parents=True, exist_ok=True)
    for old in VERIFY.glob("*.png"):
        old.unlink()

    version_line = ""
    for line in (DEV / "aviutl2.txt").read_text(encoding="utf-8", errors="replace").splitlines():
        if "version" in line.lower():
            version_line = line.strip()
            break
    print(f"AviUtl2: {version_line}")

    with Image.open(SAMPLE_JPG) as src:
        source_size = src.size
        sample = src.convert("RGB").resize((W, H), Image.LANCZOS)
    sample.save(SAMPLE_PNG)
    orig_rgb = np.asarray(sample, dtype=np.float64) / 255.0
    print(f"入力画像: {SAMPLE_JPG.name} {source_size} -> {SAMPLE_PNG.name} {sample.size}")

    removed_old_jpg = False
    old_jpg = OUT_IMG / "example_original.jpg"
    if old_jpg.exists():
        old_jpg.unlink()
        removed_old_jpg = True
    print(f"旧 example_original.jpg 削除: {removed_old_jpg}")

    logs_before = {f.name for f in LOG_DIR.glob("*.log")} if LOG_DIR.exists() else set()
    pid = launch()
    print(f"AviUtl2 起動: pid={pid} / {time.time():.3f} -> 12秒待機")
    time.sleep(12)

    checks = []
    images = {}
    effect_hits = []
    client = None
    failure = None
    killed = False

    def check(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")

    try:
        client = MCP()
        print("AviUtl2-MCP 接続: OK, ping =", json.dumps(client.data("ping"), ensure_ascii=False))
        effects = client.data("list_effects")["effects"]
        effect_hits = [e for e in effects if "XDoGLine_Su" in e.get("name", "")]
        names = [e["name"] for e in effects]
        print("登録エフェクト:", json.dumps(effect_hits, ensure_ascii=False))
        check("エフェクト登録", XDOG in names and FDOG in names,
              f"XDoG@{XDOG in names}, FDoG={FDOG in names}, type={[e.get('type') for e in effect_hits]}")
        for eff_name in (XDOG, FDOG):
            listed = client.data("list_effect_items", {"effect": eff_name})["effect"]["items"]
            params = [it["name"] for it in listed if it.get("type") != 18 and it.get("name")]
            ok = params == EXPECTED[eff_name]
            check(f"{eff_name} のパラメータ名({len(params)}件)", ok,
                  "一致" if ok else f"actual={params}")

        timeline = client.data("inspect_timeline", {"layer_start": 0, "layer_end": 19,
                                                   "frame_start": 0, "frame_end": 4000})["timeline"]
        existing = [o["id"] for o in timeline.get("objects", [])]
        if existing:
            client.mutate("delete_objects", object_ids=existing)
            print("既存オブジェクト削除:", existing)
        client.mutate("set_scene_settings", name="XDoGLine_Su_verify", width=W, height=H,
                      rate=30, scale=1, sample_rate=48000, dry_run=False)
        ctx = client.data("get_context")["context"]
        check("シーン設定", ctx["width"] == W and ctx["height"] == H,
              f"{ctx['width']}x{ctx['height']} rate={ctx['rate']} scene={ctx['scene_name']}")
        added = client.mutate("add_media", file=str(SAMPLE_PNG.resolve()), layer=0, frame=0, length=LENGTH)
        oid = added["mutation"]["results"][0]["object_id"]
        print(f"画像オブジェクト: id={oid}, layer=0, frames=0..{LENGTH - 1}")

        def chain():
            return client.data("inspect_object_values", {"object_id": oid})["values"]["effects"]

        def chain_text():
            return " -> ".join(f"{e['index']}:{e['name']}" for e in chain())

        def eff_items(eff_name):
            for eff in chain():
                if eff["name"] == eff_name:
                    return {it["name"]: it for it in eff["items"] if it.get("type") != 18 and it.get("name")}
            raise KeyError(eff_name)

        def read_params(eff_name, param_names):
            items = eff_items(eff_name)
            return {name: items[name]["raw_value"] for name in param_names if name in items}

        def set_and_check(eff_name, item, value):
            result = client.mutate("set_track_values", object_ids=[oid],
                                   tracks=[{"effect": eff_name, "item": item, "raw_value": str(value)}])
            changed = bool(result["mutation"]["results"]) and result["mutation"]["results"][0].get("changed", False)
            raw = eff_items(eff_name)[item]["raw_value"]
            try:
                same = abs(float(raw) - float(value)) < 1e-6
            except ValueError:
                same = str(raw) == str(value)
            check(f"{eff_name} の「{item}」={value}", changed and same,
                  f"changed={changed}, raw={raw!r}")
            return raw

        def shot(tag, path, frame=FRAME, **extra):
            started = time.perf_counter()
            response = client.call("render_preview", {"frame": frame, "max_width": W, "max_height": H, **extra})
            elapsed_ms = (time.perf_counter() - started) * 1000
            parts = [p for p in response.get("content", []) if p["type"] == "image"]
            if not parts:
                raise RuntimeError("プレビュー画像なし: " + text_of(response))
            raw = base64.b64decode(parts[0]["data"])
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            mode, size, rgba = load_rgba(path)
            stats = luma_stats(rgba)
            info = {"tag": tag, "path": str(path), "bytes": len(raw), "mode": mode, "size": list(size),
                    "luma": stats, "ms": elapsed_ms, "rgba": rgba}
            images[tag] = info
            line = (f"{tag:<28} {size[0]}x{size[1]} {mode:<4} {len(raw):>7} bytes "
                    f"{elapsed_ms:6.1f} ms  luma mean={stats['mean']:.4f} min={stats['min']:.4f} "
                    f"max={stats['max']:.4f} std={stats['std']:.4f}")
            if "A" in mode:
                a = alpha_stats(rgba)
                info["alpha"] = a
                line += (f"  alpha min={a['min']:.3f} max={a['max']:.3f} mean={a['mean']:.3f} "
                         f"transparent={a['transparent_ratio']:.3f} opaque={a['opaque_ratio']:.3f}")
            print(line)
            return info

        res_orig = shot("example_original", OUT_IMG / "example_original.png")
        print("チェーン(効果なし):", chain_text())
        orig_mae = mae_rgb(res_orig["rgba"], orig_rgb.reshape(H, W, 3))
        check("元画像プレビュー", orig_mae < 0.03, f"縮小入力とのMAE={orig_mae:.4f}")

        client.mutate("add_effect", object_id=oid, effect=XDOG)
        print("XDoG 追加後チェーン:", chain_text())
        check("XDoG 追加", any(e["name"] == XDOG for e in chain()), chain_text())
        print("XDoG 既定値:", json.dumps(read_params(XDOG, EXPECTED[XDOG]), ensure_ascii=False))
        res_xdog = shot("example_xdog", OUT_IMG / "example_xdog.png")

        set_and_check(XDOG, "白黒反転", "1")
        res_xinv = shot("xdog_invert", VERIFY / "xdog_invert.png")
        delta = mae_rgb(res_xdog["rgba"], res_xinv["rgba"])
        check("XDoG 白黒反転", delta > 0.02,
              f"既定とのMAE={delta:.4f}, luma mean {res_xdog['luma']['mean']:.4f} -> {res_xinv['luma']['mean']:.4f}")
        set_and_check(XDOG, "白黒反転", "0")
        xdog_index = [e["index"] for e in chain() if e["name"] == XDOG][0]
        client.mutate("delete_effect", object_id=oid, effect_index=xdog_index)
        check("XDoG 削除", all(e["name"] != XDOG for e in chain()), chain_text())

        client.mutate("add_effect", object_id=oid, effect=FDOG)
        print("FDoG 追加後チェーン:", chain_text())
        check("FDoG 追加", any(e["name"] == FDOG for e in chain()), chain_text())
        print("FDoG 既定値:", json.dumps(read_params(FDOG, EXPECTED[FDOG]), ensure_ascii=False))
        res_fdog = shot("example_fdog", OUT_IMG / "example_fdog.png")

        set_and_check(FDOG, "白黒反転", "1")
        res_finv = shot("fdog_invert", VERIFY / "fdog_invert.png")
        delta = mae_rgb(res_fdog["rgba"], res_finv["rgba"])
        check("FDoG 白黒反転", delta > 0.02,
              f"既定とのMAE={delta:.4f}, luma mean {res_fdog['luma']['mean']:.4f} -> {res_finv['luma']['mean']:.4f}")
        set_and_check(FDOG, "白黒反転", "0")

        set_and_check(FDOG, "元画像と合成", "50")
        res_blend = shot("fdog_blend50", VERIFY / "fdog_blend50.png")
        base_mae = mae_rgb(res_fdog["rgba"], orig_rgb.reshape(H, W, 3))
        blend_mae = mae_rgb(res_blend["rgba"], orig_rgb.reshape(H, W, 3))
        check("FDoG 元画像と合成50%", blend_mae < base_mae * 0.8,
              f"元画像とのMAE 既定={base_mae:.4f} -> 合成50%={blend_mae:.4f}")
        set_and_check(FDOG, "元画像と合成", "0")

        set_and_check(FDOG, "背景", "透明(線のみ)")
        res_trans = shot("fdog_transparent", VERIFY / "fdog_transparent.png")
        alpha = res_trans.get("alpha", {})
        check("FDoG 透明背景のアルファ", "A" in res_trans["mode"] and alpha.get("min", 1) <= 0.002
              and alpha.get("max", 0) >= 0.998,
              f"mode={res_trans['mode']}, alpha={alpha}")
        set_and_check(FDOG, "背景", "背景色(紙)")

        for item, value in OVERLAY:
            set_and_check(FDOG, item, value)
        print("FDoG オーバーレイ設定:", json.dumps(read_params(FDOG, EXPECTED[FDOG]), ensure_ascii=False))
        res_overlay = shot("example_fdog_overlay", OUT_IMG / "example_fdog_overlay.png")
        delta = mae_rgb(res_fdog["rgba"], res_overlay["rgba"])
        check("FDoG オーバーレイ描画", delta > 0.02,
              f"既定とのMAE={delta:.4f}, luma mean {res_fdog['luma']['mean']:.4f} -> {res_overlay['luma']['mean']:.4f}")

        for item, value in FDOG_DEFAULTS:
            set_and_check(FDOG, item, value)
        res_fdog2 = shot("fdog_default_again", VERIFY / "fdog_default_again.png")
        d_mae, d_max = mae_rgb(res_fdog["rgba"], res_fdog2["rgba"]), max_rgb(res_fdog["rgba"], res_fdog2["rgba"])
        check("FDoG 既定値復元の再現性", d_max < 0.002, f"既定とのMAE={d_mae:.6f}, max={d_max:.5f}")

        client.mutate("add_effect", object_id=oid, effect="ぼかし")
        print("後続エフェクト追加後チェーン:", chain_text())
        blur_items = eff_items("ぼかし")
        print("ぼかし 既定値:", json.dumps({k: v.get("raw_value") for k, v in blur_items.items()}, ensure_ascii=False))
        set_result = client.mutate("set_track_values", object_ids=[oid],
                                   tracks=[{"effect": "ぼかし", "item": "範囲", "raw_value": "12"}])
        print("ぼかし 範囲=12:", json.dumps(set_result["mutation"]["results"], ensure_ascii=False))
        res_blur = shot("fdog_then_blur", VERIFY / "fdog_then_blur.png")
        chain_names = [e["name"] for e in chain()]
        order_ok = chain_names.index(FDOG) < chain_names.index("ぼかし") and chain_names.count(FDOG) == 1
        edge_base = gradient_energy(res_fdog2["rgba"])
        edge_blur = gradient_energy(res_blur["rgba"])
        check("後続のぼかしが有効", order_ok and edge_blur < edge_base * 0.8,
              f"順序={chain_names}, 高周波エネルギー {edge_base:.4f} -> {edge_blur:.4f}")
        blur_index = [e["index"] for e in chain() if e["name"] == "ぼかし"][0]
        client.mutate("delete_effect", object_id=oid, effect_index=blur_index)

        timeline = client.data("inspect_timeline", {"layer_start": 0, "layer_end": 9,
                                                   "frame_start": 0, "frame_end": 4000})["timeline"]
        if timeline.get("objects"):
            client.mutate("delete_objects", object_ids=[o["id"] for o in timeline["objects"]])
        red_png = VERIFY / "red_underlay.png"
        Image.new("RGB", (W, H), RED).save(red_png)
        red_add = client.mutate("add_media", file=str(red_png.resolve()), layer=0, frame=0, length=LENGTH)
        red_id = red_add["mutation"]["results"][0]["object_id"]
        fg_add = client.mutate("add_media", file=str(SAMPLE_PNG.resolve()), layer=1, frame=0, length=LENGTH)
        fg_id = fg_add["mutation"]["results"][0]["object_id"]
        client.mutate("add_effect", object_id=fg_id, effect=FDOG)
        client.mutate("set_track_values", object_ids=[fg_id],
                      tracks=[{"effect": FDOG, "item": "背景", "raw_value": "透明(線のみ)"}])
        print(f"透過合成テスト配置: 赤下地 id={red_id} layer=0, FDoG id={fg_id} layer=1")
        res_red = shot("fdog_transparent_over_red", VERIFY / "fdog_transparent_over_red.png")
        alpha_tr = res_trans["rgba"][..., 3]
        rgb_red = res_red["rgba"][..., :3] * 255.0
        mask_trans = alpha_tr < 0.02
        mask_ink = alpha_tr > 0.98
        bg_px = rgb_red[mask_trans]
        ink_px = rgb_red[mask_ink]
        bg_mean = bg_px.mean(axis=0) if bg_px.size else np.zeros(3)
        ink_mean = ink_px.mean(axis=0) if ink_px.size else np.zeros(3)
        bg_ok = bg_px.size > 0 and float(np.abs(bg_mean - np.array(RED)).max()) < 3.0
        ink_ok = ink_px.size > 0 and float(np.abs(ink_mean - LINE_RGB).max()) < 5.0
        check("透明背景で下レイヤーが透ける", bg_ok and ink_ok,
              f"透明部の平均RGB={np.round(bg_mean, 2).tolist()} (期待{RED}), "
              f"線部の平均RGB={np.round(ink_mean, 2).tolist()} (期待{[26, 26, 26]}), "
              f"透明部={mask_trans.mean():.3f}, 線部={mask_ink.mean():.3f}")

    except Exception as exc:
        failure = exc
        traceback.print_exc()
    finally:
        if client is not None:
            try:
                client.close()
            except Exception as exc:
                print("MCP終了エラー:", exc)
        killed = stop(pid)
        print(f"AviUtl2 終了: pid={pid}, 停止確認={killed}")
        new_logs = sorted(f for f in LOG_DIR.glob("*.log") if f.name not in logs_before) if LOG_DIR.exists() else []
        error_lines = []
        for log in new_logs:
            text = log.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
            errs = [ln for ln in lines if any(k in ln for k in ("ERROR", "D3DCompile", "error X", "スクリプトエラー"))]
            error_lines.extend(errs)
            print(f"ログ {log.name}: {len(lines)}行 / エラー系 {len(errs)}件")
            for ln in errs[:10]:
                print("  ", ln[:300])
        if not new_logs:
            print("新規エラーログなし (data/Log に新規 aviutl2_*.log なし)")
        check("実行後プロセス終了", killed, f"pid={pid}")
        check("ログにエラーなし", len(error_lines) == 0, f"新規ログ {len(new_logs)}件 / エラー行 {len(error_lines)}件")

    print("\n=== 結果 ===")
    for tag, info in images.items():
        print(f"画像 {tag}: {info['size'][0]}x{info['size'][1]} mode={info['mode']} bytes={info['bytes']} "
              f"ms={info['ms']:.1f} luma mean={info['luma']['mean']:.4f} std={info['luma']['std']:.4f}")
    failed = [c for c in checks if not c["ok"]]
    print(f"チェック: {len(checks) - len(failed)}/{len(checks)} PASS, {len(failed)} FAIL")

    summary = {
        "aviutl2": version_line,
        "effects": effect_hits,
        "images": {tag: image_info(info) for tag, info in images.items()},
        "checks": checks,
        "removed_old_jpg": removed_old_jpg,
        "exit": "error" if failure else ("fail" if failed else "ok"),
    }
    (VERIFY / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if failure is not None or failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
