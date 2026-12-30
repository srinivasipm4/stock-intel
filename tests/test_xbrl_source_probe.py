import unittest

from xbrl_source_probe import candidate_instance_links, has_inline_xbrl_markers


class XbrlSourceProbeTests(unittest.TestCase):
    def test_accepts_only_same_host_https_xml_links(self):
        html = """
        <a href="/corporate/ixbrl/report.xml">Instance</a>
        <a href="http://nsearchives.nseindia.com/a.xml">HTTP</a>
        <a href="https://evil.example/a.xml">External</a>
        <a href="/corporate/report.pdf">PDF</a>
        """
        self.assertEqual(
            candidate_instance_links(html, "https://nsearchives.nseindia.com/page.html"),
            ["https://nsearchives.nseindia.com/corporate/ixbrl/report.xml"],
        )

    def test_rejects_non_xml_and_duplicate_links(self):
        html = '<a href="/view.html">View</a><a href="/a.xml">A</a><a href="/a.xml">Again</a>'
        self.assertEqual(
            candidate_instance_links(html, "https://nsearchives.nseindia.com/page.html"),
            ["https://nsearchives.nseindia.com/a.xml"],
        )

    def test_detects_inline_and_instance_markers(self):
        self.assertTrue(has_inline_xbrl_markers(b"<ix:nonFraction name='gaap:Revenue'>1</ix:nonFraction>"))
        self.assertTrue(has_inline_xbrl_markers(b"<xbrli:context id='c1'/>"))
        self.assertFalse(has_inline_xbrl_markers(b"<html><table><tr><td>Revenue</td></tr></table></html>"))


if __name__ == "__main__":
    unittest.main()
