"""The dashboard is checked in a desktop browser: no test may set a phone width."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit  # noqa: E402,F401  (isolation of a direct run)

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PHONE = (	# the viewport arguments, also over several lines; a bare number elsewhere is no width
	re.compile(r"\b(?:open|panel|tour|set_?[Vv]iewport\w*|viewport)\s*\(\s*[2-5]\d\d\b"),
	re.compile(r"[\[(]\s*(?:320|360|375|390|393|412|414|430)\s*,\s*[5-9]\d\d\s*[\])]"),	# a width and height pair
	re.compile(r"[\[,]\s*(?:375|390|393)\s*(?=,\s*\d{3,4}\s*\])"),	# a list of widths
	re.compile(r"\bfor\b\s*\(?\s*(?:(?:const|let|var)\s+)?(?:w|\w*[Ww]idths?)\s+(?:in|of)\s*[\[(][^\])]*?\b(?:320|360|375|390|393|412|414|430)\b"),	# a loop over widths, Python or JavaScript
	re.compile(r"(?:\b(?:open|panel|tour)|[Vv]iewport\w*)\W{0,4}\{[^{}]{0,200}?\bwidth\b\W{1,4}[1-5]\d\d\b"),	# a viewport object
	re.compile(r"--window-size=[1-5]\d\d\b"),
	re.compile(r"DeviceMetricsOverride[^;)]{0,200}?\bwidth\W{1,4}[1-5]\d\d\b"),
)


def phone_widths(text):
	"""Numbers of the lines of TEXT which set or name a phone width."""
	return sorted({text.count("\n", 0, found.end()) + 1 for rx in PHONE for found in rx.finditer(text)})


class NoPhoneWidth(unittest.TestCase):
	"""A phone width in a test is refused."""

	def test_planted_widths_are_found(self):
		"""Each way of asking for a narrow page is seen; desktop sizes are not."""
		for line in ("await open(390, 844);", "for (const w of [390, 1280])", "panel(360, 800)",
		             "send('Emulation.setDeviceMetricsOverride', { width: 500, height: 900 })", "'--window-size=480,900'",
		             "await open(400, 800);", "set_viewport(480)", "[[375, 812]]",
		             "for width in (1280, 390):", "tour(390, 844, theme)"):
			self.assertEqual(phone_widths(line), [1], line)
		for text in ("send('Emulation.setDeviceMetricsOverride', {\n  height: 900,\n  width: 500 })",
		             "self.js({'method': 'Emulation.setDeviceMetricsOverride',\n         'params': {'width': 480,\n         'height': 900}})"):
			self.assertTrue(phone_widths(text), text)
		for text in ('page.set_viewport_size({"width": 390, "height": 844})', "await page.setViewportSize({ width: 390, height: 844 });",
		             "for (const w of [1440, 430]) await shot(w);", "for (let width of [1280, 430]) {", "for width in (\n    1280,\n    430):"):
			self.assertTrue(phone_widths(text), text)
		for line in ("await open(1280, 720);", "[800, 720]", "NOW - 360", "-2.375", "'--window-size=1280,900'",
		             "clip: { width: 360, height: 40 }", "timeout=375", "time.sleep(390)", "raise SystemExit(393)",
		             "for width in (1280, 800):", "for (const w of [1440, 1280])", "setViewportSize({ width: 1280, height: 390 })", "tour(1280, 900, theme)", "for code in (1, 390):", "detour(390, 1)",
		             "send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900 });\nclip({ width: 360 })"):
			self.assertEqual(phone_widths(line), [], line)

	def test_no_phone_width_in_the_tests(self):
		"""Every test script of the kit."""
		found = []
		for folder, _dirs, files in os.walk(TESTS):
			for name in files:
				path = os.path.join(folder, name)
				if not name.endswith((".py", ".mjs", ".js", ".sh")) or path == os.path.abspath(__file__):
					continue
				with open(path, encoding="utf-8", errors="replace") as f:
					found += ["%s:%d" % (os.path.relpath(path, TESTS), n) for n in phone_widths(f.read())]
		self.assertEqual(found, [], "phone widths are not tested: check the page at 1280 px")


if __name__ == "__main__":
	unittest.main(verbosity=2)
