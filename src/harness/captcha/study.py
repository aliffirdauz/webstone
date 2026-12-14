"""Evidence-bound benchmark inventory charts; study observations stay outside Git."""

import math

from harness.reporting.presentation import esc
from harness.reporting.publication_privacy import require_public_method_options
from harness.results.client import public_evidence_url


def render(study, language):
    """Render measured counts without combining unlike populations or protocols."""
    if study.get("schema") != 1 or not study.get("panels"):
        raise ValueError("Benchmark study needs versioned chart panels")
    require_public_method_options(study)
    result = ["<p>" + esc(study["summary"][language]) + "</p>"] if "summary" in study else []
    for panel in study["panels"]:
        title, note, unit = (panel[key][language] for key in ("title", "note", "unit"))
        rows = panel["rows"]
        if not rows:
            raise ValueError("Study chart population is empty")
        values = [row["value"] for row in rows]
        maximum = panel["maximum"]
        if any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
            for v in [maximum, *values]
        ):
            raise ValueError("Study chart needs finite nonnegative numbers")
        if maximum <= 0 or max(values) > maximum:
            raise ValueError("Study chart axis does not cover its population")
        if "total" in panel:
            total = panel["total"]
            if (
                isinstance(total, bool)
                or not isinstance(total, (int, float))
                or not math.isfinite(total)
            ):
                raise ValueError("Study total must be finite")
            exact = all(isinstance(v, int) for v in [total, *values])
            agrees = (
                sum(values) == total
                if exact
                else math.isclose(math.fsum(values), total, rel_tol=1e-12, abs_tol=1e-12)
            )
            if not agrees:
                raise ValueError("Study chart counts disagree with declared population")
        bars = []
        for row in rows:
            label, value = row["label"][language], row["value"]
            if "interval" in row:
                lower, upper = row["interval"]
                if not (0 <= lower <= value <= upper <= maximum):
                    raise ValueError("Study interval does not contain its estimate")
                mark = (
                    f'<i class="study-interval" style="left:{100 * lower / maximum:.4f}%;width:{100 * (upper - lower) / maximum:.4f}%"></i>'
                    f'<i class="study-point" style="left:{100 * value / maximum:.4f}%"></i>'
                )
                shown = f"{value:g} ({lower:.1f}–{upper:.1f})"
            else:
                mark = f'<i style="width:{100 * value / maximum:.4f}%"></i>'
                shown = f"{value:g}"
            bars.append(
                '<div class="study-row"><span>' + esc(label) + "</span>"
                '<div class="study-track">' + mark + "</div><b>" + esc(shown) + "</b></div>"
            )
        if not panel["sources"]:
            raise ValueError("Study charts need source attribution")
        links = []
        for source in panel["sources"]:
            if not public_evidence_url(source["url"]):
                raise ValueError("Study source must be a public HTTPS URL without credentials")
            links.append('<a href="' + esc(source["url"]) + '">' + esc(source["label"]) + "</a>")
        result.append(
            '<figure class="study-panel"><h2>'
            + esc(title)
            + "</h2><p>"
            + esc(unit)
            + " · 0–"
            + esc(f"{maximum:g}")
            + "</p>"
            + "".join(bars)
            + "<figcaption>"
            + esc(note)
            + " "
            + " · ".join(links)
            + "</figcaption></figure>"
        )
    return "<div data-benchmark-study>" + "".join(result) + "</div>"
