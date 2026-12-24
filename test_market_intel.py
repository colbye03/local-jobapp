from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import ats_preflight
import market_intel


def data():
    return {"status": "REQUEST_SUCCEEDED", "Results": {"series": [
        {"seriesID": key, "data": [
            {"year": "2026", "period": "M13", "value": "999"},
            {"year": "2025", "period": "M10", "value": "5.0" if meta[1] == "%" else "100"},
            {"year": "2026", "period": "M11", "value": "-"},
            {"year": "2026", "period": "M10", "value": "4.0" if meta[1] == "%" else "102"},
        ]} for key, meta in market_intel.SERIES.items()]}}


def article(revision, size):
    return (f'<h1>Unsuccessful resume parse</h1><time datetime="{revision}T00:00:00Z"></time>'
            f"<p>Greenhouse can't parse resumes larger than {size}MB.</p><p>columned layout</p>").encode()


class MarketIntelTests(unittest.TestCase):
    def test_year_over_year_uses_same_month_and_correct_units(self):
        unemployment, payroll, *_ = market_intel.parse_series(data())
        self.assertEqual(unemployment["period"], "2026-10")
        self.assertIn("-1 percentage points", market_intel.describe(unemployment))
        self.assertIn("+2 %", market_intel.describe(payroll))

    def test_daily_throttle_and_cache_preservation_on_fetch_failure(self):
        now = datetime(2026, 12, 24, tzinfo=timezone.utc)
        calls = []

        def fetch(url, payload=None):
            calls.append((url, payload))
            return json.dumps(data()).encode() if payload else article("2026-11-30", 2.5)

        def partial(url, payload=None):
            if payload:
                raise OSError("Network unavailable")
            return article("2026-12-25", 2.0)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "intel.json"
            before = market_intel.refresh(cache, fetch, now)
            self.assertEqual(calls, [(market_intel.BLS_URL, {"seriesid": list(market_intel.SERIES)}),
                                     (market_intel.GREENHOUSE, None)])
            self.assertEqual(market_intel.refresh(cache, fetch, now + timedelta(hours=5)), before)
            self.assertEqual(len(calls), 2)
            after = market_intel.refresh(cache, partial, now + timedelta(days=1))
            self.assertEqual(after["bls"]["state"], "stale")
            self.assertEqual(after["bls"]["data"], before["bls"]["data"])
            self.assertEqual(after["ats"]["data"]["parse_limit_mb"], 2)
            self.assertEqual(after["ats"]["previous"]["revision"], "2026-11-30")
            self.assertEqual(market_intel.source_state(before["ats"], now + timedelta(days=3)), "stale")

    def test_docx_flags_layout_without_leaking_extracted_text(self):
        with tempfile.TemporaryDirectory() as directory:
            resume = Path(directory) / "resume.docx"
            namespace = ats_preflight.W[1:-1]
            with zipfile.ZipFile(resume, "w") as package:
                package.writestr("word/document.xml", f'<w:document xmlns:w="{namespace}"><w:body>'
                                 '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Private text</w:t></w:r></w:p></w:tc>'
                                 '</w:tr></w:tbl><w:sectPr><w:cols w:num="2"/></w:sectPr></w:body></w:document>')
                package.writestr("word/header1.xml", f'<w:hdr xmlns:w="{namespace}"><w:p><w:r>'
                                 '<w:t>Private contact</w:t></w:r></w:p></w:hdr>')
            record = ats_preflight.inspect(resume, 0.0001)
            self.assertEqual(record["words"], 2)
            for text in ("documented", "Header/footer", "Tables", "Multi-column"):
                self.assertTrue(any(text in flag for flag in record["flags"]))
            self.assertNotIn("Private", str(record))


if __name__ == "__main__":
    unittest.main()
