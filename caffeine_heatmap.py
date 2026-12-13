# QPX の発現ヒートマップ関数（Polars ネイティブ）
#
# 入力:
# - df は QPX のノード選択結果 list/tuple。df[0]=遺伝子層, df[1]=転写物層(polars.DataFrame)。
#   gene_df(df[0]) には xref_id, gene_synonym が必要。
#   tx_df(df[1]) には xref_id, transcript_id が必要。xref_id の右側を発現サンプル列として扱う。
# - origin_df は親由来テーブル(polars.DataFrame, transcript_id をキー)。任意。
#   列: transcript_id, call(canephora-like/eugenioides-like/no_hit),
#       delta_bitscore_canephora_minus_eugenioides(符号付き, no_hit は null)。
#   渡すと左に origin 列(C/E/—)と Δbit 列(符号付き＋|Δ|比例バー)が付く。
# - origin(旧, xref_id キーの dict)も後方互換で残置。origin_df があればそちらが優先。
#
# 使い方（このファイルと同じディレクトリの Notebook から）:
#   from caffeine_heatmap import plot_expression_heatmap_html, plot_expression_heatmap
#   plot_expression_heatmap_html(df, origin_df=origin_df)        # numpy不要・HTML
#   fig, ax = plot_expression_heatmap(df, origin_df=origin_df)   # numpy/matplotlib版
import html
import math

import polars as pl

_DELTA_COL = "delta_bitscore_canephora_minus_eugenioides"
_CALL_STYLE = {
    "canephora-like":   ("C", "#2b6cb0"),   # canephora=青
    "eugenioides-like": ("E", "#dd6b20"),   # eugenioides=橙
    "no_hit":           ("—", "#9aa0a6"),
}

def _call_tag_color(call):
    return _CALL_STYLE.get(call, ((call or ""), "#666"))

def _sample_cols(d: pl.DataFrame):
    if "xref_id" not in d.columns:
        raise ValueError("tx_df(df[1]) に xref_id 列が必要です。")
    cols = d.columns
    samples = cols[cols.index("xref_id") + 1:]
    if not samples:
        raise ValueError("tx_df(df[1]) の xref_id より右側に発現量サンプル列が必要です。")
    return samples

def _primary_symbol(syn: str) -> str:
    return (syn or "").split(",")[0]

def _validate_input(df):
    if not isinstance(df, (list, tuple)) or len(df) < 2:
        raise ValueError("df は df[0]=遺伝子層, df[1]=転写物層を含む list/tuple にしてください。")
    gene_df, tx_df = df[0], df[1]
    if not isinstance(gene_df, pl.DataFrame) or not isinstance(tx_df, pl.DataFrame):
        raise TypeError("df[0] と df[1] は polars.DataFrame である必要があります。")
    missing_gene = sorted({"xref_id", "gene_synonym"} - set(gene_df.columns))
    missing_tx = sorted({"xref_id", "transcript_id"} - set(tx_df.columns))
    if missing_gene:
        raise ValueError(f"gene_df(df[0]) に必要な列がありません: {missing_gene}")
    if missing_tx:
        raise ValueError(f"tx_df(df[1]) に必要な列がありません: {missing_tx}")
    if gene_df.height == 0 or tx_df.height == 0:
        raise ValueError("gene_df(df[0]) と tx_df(df[1]) は、どちらも1行以上必要です。")

def _build_provenance_map(origin_df: pl.DataFrame):
    """transcript_id -> (call, delta) を作る。"""
    if not isinstance(origin_df, pl.DataFrame):
        raise TypeError("origin_df は polars.DataFrame にしてください。")
    if "transcript_id" not in origin_df.columns or "call" not in origin_df.columns:
        raise ValueError("origin_df に transcript_id と call 列が必要です。")
    has_delta = _DELTA_COL in origin_df.columns
    m = {}
    for r in origin_df.iter_rows(named=True):
        m[r["transcript_id"]] = (r.get("call"), r.get(_DELTA_COL) if has_delta else None)
    return m

def _resolve_prov_map(df, origin=None, origin_df=None):
    """origin_df(転写物キー)を優先。無ければ旧 origin(xref キー dict)を転写物へ展開。"""
    if origin_df is not None:
        return _build_provenance_map(origin_df)
    if origin:
        tx_df = df[1]
        out = {}
        for r in tx_df.iter_rows(named=True):
            x = r["xref_id"]
            if x in origin:
                out[r["transcript_id"]] = (origin[x], None)
        return out
    return {}

def _collect_heatmap_data(df, prov_map=None):
    _validate_input(df)
    gene_df, tx_df = df[0], df[1]
    samples = _sample_cols(tx_df)
    prov_map = prov_map or {}
    rows, group_bounds, start = [], [], 0
    for gr in gene_df.iter_rows(named=True):
        sym = _primary_symbol(gr["gene_synonym"])
        sub = tx_df.filter(pl.col("xref_id") == gr["xref_id"])
        for tr in sub.iter_rows(named=True):
            tid = tr["transcript_id"]
            call, delta = prov_map.get(tid, (None, None))
            try:
                vals = [float(tr[s]) for s in samples]
            except (TypeError, ValueError) as e:
                raise ValueError(
                    f"発現量サンプル列は数値である必要があります。transcript_id={tid} を確認してください。"
                ) from e
            rows.append({"label": f"{sym} · {tid}", "transcript_id": tid,
                         "values": vals, "call": call, "delta": delta})
        start += sub.height
        group_bounds.append(start)
    if not rows:
        raise ValueError("gene_df(df[0]) と tx_df(df[1]) の xref_id が一致する転写物がありません。")
    return samples, rows, group_bounds

def plot_expression_heatmap_html(df, origin_df=None, origin: dict | None = None,
                                 log: bool = True,
                                 title: str = "Caffeine pathway — transcript expression"):
    """numpy/matplotlib なしで、Notebook表示用HTMLヒートマップを作る。
       origin_df を渡すと origin 列(C/E/—)と Δbit 列(符号付き＋|Δ|比例バー)が付く。"""
    prov_map = _resolve_prov_map(df, origin=origin, origin_df=origin_df)
    samples, rows, group_bounds = _collect_heatmap_data(df, prov_map)
    show_prov = bool(prov_map)

    vmax = max((math.log1p(v) if log else v for r in rows for v in r["values"]), default=1.0) or 1.0
    max_abs_delta = max((abs(r["delta"]) for r in rows if r["delta"] is not None), default=1.0) or 1.0
    group_bound_set = set(group_bounds[:-1])

    def bg_color(scaled):
        t = max(0.0, min(1.0, scaled / vmax))
        if t < 0.5:
            p = t / 0.5
            r = round(247 + (107 - 247) * p); g = round(251 + (174 - 251) * p); b = round(255 + (214 - 255) * p)
        else:
            p = (t - 0.5) / 0.5
            r = round(107 + (8 - 107) * p); g = round(174 + (48 - 174) * p); b = round(214 + (107 - 214) * p)
        return f"rgb({r},{g},{b})"

    # ヘッダ
    head = ["<th class='row-label'></th>"]
    if show_prov:
        head.append("<th>origin</th><th>Δbit&nbsp;(C−E)</th>")
    head += [f"<th>{html.escape(str(s))}</th>" for s in samples]
    out = [f"<tr>{''.join(head)}</tr>"]

    for i, r in enumerate(rows):
        sep = " group-sep" if i in group_bound_set else ""
        cells = [f"<th class='row-label'>{html.escape(r['label'])}</th>"]
        if show_prov:
            tag, col = _call_tag_color(r["call"])
            cells.append(f"<td style='font-weight:700;color:{col}'>{html.escape(tag)}</td>")
            d = r["delta"]
            if d is None:
                cells.append("<td style='color:#9aa0a6'>—</td>")
            else:
                pct = min(100.0, abs(d) / max_abs_delta * 100.0)
                bcol = "#2b6cb0" if d > 0 else "#dd6b20"
                cells.append(
                    f"<td style='background:linear-gradient(90deg,{bcol}33 {pct:.0f}%,"
                    f"transparent {pct:.0f}%);color:{bcol};font-weight:600'>{d:+.0f}</td>"
                )
        for raw in r["values"]:
            scaled = math.log1p(raw) if log else raw
            text = f"{raw:.0f}" if raw >= 1 else ("·" if raw > 0 else "")
            fg = "white" if scaled > vmax * 0.55 else "#555"
            cells.append(f"<td style='background:{bg_color(scaled)};color:{fg}'>{html.escape(text)}</td>")
        out.append(f"<tr class='{sep}'>{''.join(cells)}</tr>")

    scale_label = "log1p(expression)" if log else "expression"
    legend = (" / origin: C=canephora-like, E=eugenioides-like, —=no_hit"
              " / Δbit = canephora−eugenioides bitscore (bar ∝ |Δbit|)") if show_prov else ""
    table = "\n".join(out)
    doc = f"""
<style>
.expr-heatmap-wrap {{ font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; max-width:100%; overflow-x:auto; }}
.expr-heatmap-title {{ font-weight:700; margin:0 0 8px 0; }}
.expr-heatmap-note {{ color:#555; font-size:12px; margin:6px 0 0 0; }}
.expr-heatmap {{ border-collapse:collapse; font-size:12px; }}
.expr-heatmap th, .expr-heatmap td {{ border:1px solid #ddd; padding:4px 7px; text-align:center; white-space:nowrap; }}
.expr-heatmap th {{ background:#f6f6f6; font-weight:600; }}
.expr-heatmap .row-label {{ text-align:left; font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; position:sticky; left:0; z-index:1; }}
.expr-heatmap tr.group-sep th, .expr-heatmap tr.group-sep td {{ border-top:2px solid #999; }}
</style>
<div class="expr-heatmap-wrap">
  <div class="expr-heatmap-title">{html.escape(title)}</div>
  <table class="expr-heatmap">{table}</table>
  <div class="expr-heatmap-note">color scale: {html.escape(scale_label)} / cell text: original expression{html.escape(legend)}</div>
</div>
"""
    try:
        from IPython.display import HTML
    except ImportError:
        return doc
    return HTML(doc)

def plot_expression_heatmap(df, origin_df=None, origin: dict | None = None,
                            log: bool = True,
                            title: str = "Caffeine pathway — transcript expression"):
    """matplotlib版。origin_df/origin があれば行ラベルに由来タグ [C]/[E]/— を付す。"""
    try:
        import numpy as np
        import matplotlib.pyplot as plt
        from matplotlib.colors import LinearSegmentedColormap
    except ImportError as e:
        raise ImportError("numpy/matplotlib が無い環境では plot_expression_heatmap_html(df) を使ってください。") from e

    prov_map = _resolve_prov_map(df, origin=origin, origin_df=origin_df)
    samples, rows, group_bounds = _collect_heatmap_data(df, prov_map)
    row_labels = [r["label"] + (f"  [{_call_tag_color(r['call'])[0]}]" if r["call"] else "") for r in rows]
    M = np.array([r["values"] for r in rows], dtype=float)
    V = np.log1p(M) if log else M

    fig, ax = plt.subplots(figsize=(1.1 * len(samples) + 3, 0.55 * len(row_labels) + 2))
    cmap = LinearSegmentedColormap.from_list("expr", ["#f7fbff", "#6baed6", "#08306b"])
    im = ax.imshow(V, aspect="auto", cmap=cmap, vmin=0)
    ax.set_xticks(range(len(samples))); ax.set_xticklabels(samples, rotation=45, ha="right", fontsize=9)
    ax.set_yticks(range(len(row_labels))); ax.set_yticklabels(row_labels, fontsize=9, family="monospace")
    vmax = V.max() if V.size else 1
    for i in range(M.shape[0]):
        for j in range(M.shape[1]):
            v = M[i, j]
            ax.text(j, i, f"{v:.0f}" if v >= 1 else ("·" if v > 0 else ""),
                    ha="center", va="center", fontsize=7.5,
                    color="white" if V[i, j] > vmax * 0.55 else "#555")
    for b in group_bounds[:-1]:
        ax.axhline(b - 0.5, color="#bbb", lw=1.0)
    cbar = fig.colorbar(im, ax=ax, fraction=0.025, pad=0.02)
    cbar.set_label("log1p(expression)" if log else "expression", fontsize=9)
    ax.set_title(title, fontsize=12, weight="bold", loc="left")
    plt.tight_layout()
    return fig, ax
