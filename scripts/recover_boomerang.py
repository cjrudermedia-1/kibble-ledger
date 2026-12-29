"""Build an independent XMLTV fallback in a read-only job with a pinned parser."""
import sys
import tempfile
from pathlib import Path
import os
import urllib.request


def recover(parser, dest):
    at = parser.now()
    with tempfile.TemporaryDirectory() as tmp:
        old = Path.cwd()
        try:
            os.chdir(tmp)
            parser.build_epg.build_epg()
            candidate = Path("epg.xml").read_bytes()
        finally:
            os.chdir(old)
    if not any(a <= at < b for a, b in parser.guide_spans(candidate)):
        raise ValueError("No current verified schedule from independent source")
    prior = None
    try:
        with urllib.request.urlopen(parser.RAW + "/epg.xml", timeout=12) as response:
            data = response.read(2097153)
        if len(data) <= 2097152:
            parser.guide_spans(data)
            prior = data
    except Exception:
        print("::warning::Canonical XMLTV unavailable. Validating fresh schedule independently.")
    result = parser.merge_verified_guide(candidate, prior, at)
    until = parser.guide_coverage(result, parser.now())
    if prior:
        try:
            if parser.guide_coverage(prior, at) > until:
                raise RuntimeError("Canonical coverage extends further. Keeping canonical XMLTV.")
        except parser.CoverageGap:
            pass
    if len(result) > 2097152:
        raise ValueError("Oversized recovery guide")
    dest.parent.mkdir(exist_ok=True, parents=True)
    parser.write_if_changed(dest, result)
    print("Validated independent Boomerang coverage through", until.isoformat())


if __name__ == "__main__":
    sys.path.insert(0, str(Path("boomerang-parser").resolve()))
    import monitor
    recover(monitor, Path("work/boomerang-recovered.xml"))
