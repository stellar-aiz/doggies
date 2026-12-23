"""Mac の公開標本集計から、誤り率と処理時間の比較図を作る。"""

import argparse
import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.ticker import FixedLocator, StrMethodFormatter

LABELS = {
    "apple": ("Apple", "#52637b"),
    "qwen": ("Qwen 0.6B", "#a34b2e"),
    "qwen17": ("Qwen 1.7B", "#955b94"),
    "kanaria": ("Kanaria", "#397dba"),
    "haas": ("Haas", "#008575"),
}


def draw(source, output, font):
    with source.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    plt.rcParams.update(
        {
            "font.family": font,
            "font.size": 11,
            "text.color": "#192d40",
            "axes.labelcolor": "#25374a",
            "xtick.color": "#52637b",
            "ytick.color": "#52637b",
        }
    )
    fig, axes = plt.subplots(1, 2, figsize=(12, 5.4), sharey=True)
    fig.subplots_adjust(left=0.08, right=0.975, bottom=0.25, top=0.76, wspace=0.11)
    for ax, group, title in zip(
        axes, ("fleurs", "jvnv"), ("FLEURS  /  読み上げ", "JVNV  /  感情を含む発話"), strict=True
    ):
        ax.set_title(title, loc="left", fontsize=13, pad=14)
        ax.set_xscale("log")
        ax.set_xlim(9, 460)
        ax.set_ylim(2, 11)
        ax.xaxis.set_major_locator(FixedLocator([10, 20, 50, 100, 200, 400]))
        ax.xaxis.set_major_formatter(StrMethodFormatter("{x:g}"))
        ax.yaxis.set_major_locator(FixedLocator([2, 4, 6, 8, 10]))
        ax.tick_params(which="both", length=0, pad=6)
        ax.spines[:].set_visible(False)
        ax.grid(color="#e2e9ef", linewidth=0.8, zorder=0)
        ax.set_xlabel("処理時間（秒、対数目盛）", labelpad=8)
        for row in rows:
            if row["group"] != group:
                continue
            key = row["engine"]
            label, color = LABELS[key]
            x, y = float(row["total_s"]), float(row["norm_cer"])
            size = float(row["peak_rss"]) / 2**20 * 0.42
            ax.scatter(x, y, s=size, facecolor=color, alpha=0.82, linewidth=0, zorder=3)
            dx, dy, align = (0, 17, "center")
            if key == "apple":
                dx, dy, align = (9, -10, "left") if group == "jvnv" else (8, 1, "left")
            if key == "qwen17":
                dx, dy, align = (-5, -25, "right")
            ax.annotate(
                f"{label}  {y:.2f}%",
                (x, y),
                xytext=(dx, dy),
                textcoords="offset points",
                ha=align,
                va="center",
                fontsize=10,
                color=color,
            )
    axes[0].set_ylabel("文字誤り率（%）", labelpad=8)
    fig.text(0.04, 0.925, "日本語の公開音声で比べた認識精度と処理時間", size=17, weight="bold")
    fig.text(
        0.04,
        0.045,
        "各100発話、Mac で各1回。左下ほど高速・低誤り。円の面積は最大常駐メモリに比例。Apple の別サービスは計測外。",
        size=10,
        color="#52637b",
    )
    with output.open("xb") as f:
        fig.savefig(f, format="png", dpi=140)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--font", default="Hiragino Sans")
    args = parser.parse_args()
    draw(args.source, args.output, args.font)
