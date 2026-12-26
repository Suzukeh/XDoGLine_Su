# 仕組み・開発メモ

## 仕組み

### XDoG（2 パス）

1. 水平方向に σe と kσe のガウシアンを同時に計算し、`(G1_h, G2_h, α, 1)` を保存
2. 垂直方向に畳み込み、`S = (1 + p) G1 - p G2` を求めてしきい値処理・合成

### FDoG（5 パス）

1. 3x3 Sobel で構造テンソル `(gx², gx·gy, gy²)` を計算
2. 構造テンソルを σc で平滑化（水平・垂直）
3. 固有値から接線場 `(tx, ty)` を算出
4. 法線方向に 2 重ガウシアン（DoG 応答 H）を計算
5. 接線方向に H を LIC 積分し、しきい値処理・合成

画像バッファは乗算済み α（`R16G16B16A16_FLOAT`）として扱い、輝度はストレート色に戻してから BT.709 係数で計算します。ガウシアンや勾配はアルファ重み付き正規化を行い、透明領域の黒 (0) が滲んで偽エッジにならないようにしています。

## 内部仕様・命名規約

- 内部バッファは `cache:XDoG_Su_*` / `cache:FDoG_Su_*`、シェーダー名も `_Su` 付きで他スクリプトと衝突しないようにしています。
- `obj.draw()` は使用していません。後続のフィルタ効果を妨げません。

## 開発・検証

```powershell
py tools/verify_script.py              # Lua 構文・実行・cbuffer 整合・fxc コンパイル
py tools/verify_and_render_aviutl2.py  # AviUtl2 実機での検証・使用例画像の再生成
py tools/build_pkg.py                  # au2pkg の生成と検証
```

`verify_script.py` は `C:\AviUtl2\luaJIT.dll` と Windows SDK の `fxc.exe` を使います。
