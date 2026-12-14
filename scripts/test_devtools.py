import unittest

import devtools
from phone import PhoneError


def tab(url, kind="page"):
    return {"type": kind, "url": url, "id": url}


class Ours(unittest.TestCase):
    def test_finds_only_the_page_asked_for(self):
        tabs = [tab("https://mail.example.com/8789/phone"), tab("http://localhost:8789/", "page"),
                tab("http://localhost:8789/phone", "service_worker"), tab("http://localhost:8789/phone")]
        self.assertIs(devtools.ours(tabs, "8789/phone"), tabs[3])
        self.assertIs(devtools.ours(tabs, "8789"), tabs[1])
        fresh = tab("http://0123456789abcdef.localhost:8789/phone")
        self.assertIs(devtools.ours([fresh], "8789/phone"), fresh)

    def test_never_settles_for_another_tab(self):
        for url in ("https://mail.example.com/", "http://a.b.localhost:8789/phone", "http://evil-localhost:8789/phone", "http://localhost.example.com:8789/phone", "http://localhost:87890/phone"):
            with self.subTest(url), self.assertRaises(PhoneError):
                devtools.ours([tab(url)], "8789/phone")


if __name__ == "__main__":
    unittest.main()
