"""Deterministic seeded synthetic HTML document generator for property testing."""

import random


def generate_document(seed: int) -> tuple[str, list[str], str]:
    rng = random.Random(seed)
    probes: list[str] = []
    parts: list[str] = []
    counter = 0

    def next_probe(tag: str) -> str:
        nonlocal counter
        counter += 1
        pid = f"g{seed}-{tag}-{counter:03d}"
        probes.append(pid)
        return pid

    parts.append(f'<h1 data-probe="{next_probe("h1")}">Generated Document {seed}</h1>')
    section_count = rng.randint(4, 7)

    for s in range(section_count):
        inner: list[str] = []
        if rng.random() < 0.7:
            inner.append(f'<h2 data-probe="{next_probe("h2")}">Section {s + 1}</h2>')
        elem_count = rng.randint(4, 9)
        for _ in range(elem_count):
            kind = rng.choice(["p", "p", "div_p", "pre", "table", "list", "avoid", "nested"])
            if kind == "p":
                words = rng.randint(8, 28)
                txt = " ".join(f"tok{rng.randint(1, 99)}" for _ in range(words))
                inner.append(f'<p data-probe="{next_probe("p")}">Paragraph: {txt}.</p>')
            elif kind == "div_p":
                n_sub = rng.randint(2, 5)
                sub = "".join(
                    f'<p data-probe="{next_probe("dp")}">Wrapped line {j + 1} alpha beta gamma delta.</p>'
                    for j in range(n_sub)
                )
                inner.append(f'<div class="wrap">{sub}</div>')
            elif kind == "pre":
                n_lines = rng.randint(6, 18)
                pid = next_probe("pre")
                lines = "\n".join(f"pre {j + 1:02d}: sample code output" for j in range(n_lines))
                inner.append(f'<pre data-probe="{pid}">{lines}</pre>')
            elif kind == "table":
                n_rows = rng.randint(3, 8)
                rows = "".join(
                    f'<tr><td>{j + 1}</td><td data-probe="{next_probe("td")}">Cell {j + 1} value</td></tr>'
                    for j in range(n_rows)
                )
                inner.append(f"<table><tbody>{rows}</tbody></table>")
            elif kind == "list":
                n_items = rng.randint(2, 5)
                tag = rng.choice(["ul", "ol"])
                items = "".join(
                    f'<li data-probe="{next_probe("li")}">Item {j + 1}: short list entry text.</li>'
                    for j in range(n_items)
                )
                inner.append(f"<{tag}>{items}</{tag}>")
            elif kind == "avoid":
                h = rng.randint(60, 140)
                inner.append(
                    f'<div class="avoid-box" style="min-height:{h}px;" data-probe="{next_probe("av")}">'
                    f"Avoid block height {h}px.</div>"
                )
            elif kind == "nested":
                inner.append(
                    f'<div><aside><blockquote><p data-probe="{next_probe("nq")}">'
                    "Deeply nested quoted paragraph content.</p></blockquote></aside></div>"
                )

        if rng.random() < 0.35:
            parts.append(
                f'<section data-limit-label="Sec {s + 1}" data-limit-exclude="h2" data-word-max="200">{"".join(inner)}</section>'
            )
        else:
            parts.append(f'<section>{"".join(inner)}</section>')

    extra_css = (
        "main.document { padding: "
        f"{rng.choice([54, 72, 96])}px; font-size: {rng.choice([10.5, 11.5, 12.0])}pt; "
        f"line-height: {rng.choice([1.35, 1.45, 1.6])}; }}"
    )
    return "".join(parts), probes, extra_css
