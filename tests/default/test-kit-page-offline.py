"""The page shows its notice when an outside library does not load, and the dashboard server has one page only."""
from html.parser import HTMLParser
import os
import re
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

KIT = tkit.kit_dir()
# package of an outside script -> the global whose absence the page must notice
GLOBALS = {"@tabler/core": "bootstrap", "echarts": "echarts", "sortablejs": "Sortable", "alpinejs": "Alpine"}
# package the page does without: name -> the test that app.js makes before it uses it
OPTIONAL = {"marked": "window.marked?.Marked"}


def read(*parts):
	with open(os.path.join(KIT, *parts), encoding="utf-8") as stream:
		return stream.read()


class Outside(HTMLParser):
	"""The scripts and stylesheets of a page which come from another host, however their tags are written."""
	def __init__(self, page):
		super().__init__()
		self.scripts, self.styles = [], []
		self.feed(page)

	def handle_starttag(self, tag, attrs):
		attrs = {name: (value or "").strip() for name, value in attrs}
		url = attrs.get("src" if tag == "script" else "href", "")
		if re.match(r"(?i)(https?:)?//", url):
			if tag == "script":
				self.scripts.append(url)
			elif tag == "link" and "stylesheet" in attrs.get("rel", "").lower().split():
				self.styles.append(url)


def notice_problems(page, script):
	"""Why the page PAGE with the code SCRIPT would stay silent when an outside file does not load."""
	found = []
	libs = re.search(r"const LIBS = \{(.*?)\};", script, re.S)
	watched = set(re.findall(r"(\w+)\s*:", libs[1])) if libs else set()
	outside = Outside(page)
	for url in outside.scripts:
		name = re.search(r"/npm/((?:@[^/]+/)?[^@/]+)", url)
		name = name[1] if name else url
		if name in OPTIONAL:
			if OPTIONAL[name] not in script:
				found.append("%s is optional but app.js does not test for it" % name)
		elif GLOBALS.get(name) not in watched:
			found.append("no notice when %s does not load" % name)
	if outside.styles and "'--tblr-primary'" not in script:
		found.append("no notice when the stylesheet does not load")
	element = re.search(r"<div id=\"cdn-notice\"[^>]*\bhidden\b", page)
	if not element or "x-cloak" not in page or element.start() > page.index("x-cloak"):
		found.append("the hidden notice must stand before the part that the libraries draw")
	load = re.search(r"window\.addEventListener\('load'.*?\n\}\);", script, re.S)
	if not load or "getElementById('cdn-notice')" not in load[0] or ".hidden = false" not in load[0] or "Object.keys(LIBS)" not in load[0]:
		found.append("the load listener must show the notice for every library of LIBS")
	return found


def page_places(folder):
	"""Every HTML file of the kit folder FOLDER and every Python line that answers with HTML."""
	found = []
	for base, _, names in os.walk(folder):
		for name in sorted(names):
			path = os.path.join(base, name)
			rel = os.path.relpath(path, folder).replace(os.sep, "/")
			if name.endswith((".html", ".htm")):
				found.append(rel)
			elif name.endswith(".py"):
				with open(path, encoding="utf-8") as stream:
					found += [rel + " answers text/html" for line in stream if "text/html" in line]
	return sorted(found)


class Page(unittest.TestCase):
	def test_the_page_shows_the_notice(self):
		self.assertEqual(notice_problems(read("assets", "v2", "index.html"), read("assets", "v2", "app.js")), [], "a library without its notice")

	def test_the_server_has_one_page_route(self):
		self.assertEqual(page_places(KIT), ["assets/v2/index.html", "smk/dashboard/api_routes.py answers text/html"],
		                 "one dashboard page only")

	# breach: 10c
	def test_a_planted_silent_library_and_second_page_are_found(self):
		page = read("assets", "v2", "index.html") + '<script defer src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>'
		script = read("assets", "v2", "app.js")
		self.assertEqual(notice_problems(page, script), ["no notice when d3 does not load"])
		self.assertIn("the load listener must show the notice for every library of LIBS",
		              notice_problems(read("assets", "v2", "index.html"), script.replace("el.hidden = false", "el.hidden = true")))
		import tempfile
		with tempfile.TemporaryDirectory() as folder:
			for name, text in (("old.html", "<html>"), ("serve.py", "send('text/html')\n")):
				with open(os.path.join(folder, name), "w", encoding="utf-8") as stream:
					stream.write(text)
			self.assertEqual(page_places(folder), ["old.html", "serve.py answers text/html"])

	def test_other_spellings_of_a_tag_are_found(self):
		page, script = read("assets", "v2", "index.html"), read("assets", "v2", "app.js")
		for tag in ("<script src='https://x/npm/d3@7/d.js'></script>", "<SCRIPT defer SRC=https://x/npm/d3@7/d.js></SCRIPT>",
		            '<script\n  src = "//x/npm/d3@7/d.js"></script>'):
			self.assertEqual(notice_problems(page + tag, script), ["no notice when d3 does not load"], tag)
		bare = re.sub(r"<link[^>]*>", "", page)
		for tag in ("<link rel='stylesheet' href='https://x/a.css'>", '<link href="https://x/a.css" rel="stylesheet">'):
			self.assertEqual(notice_problems(bare + tag, script.replace("--tblr-primary", "")), ["no notice when the stylesheet does not load"], tag)

	def test_a_local_script_and_a_watched_library_pass(self):
		page = ('<link rel="stylesheet" href="https://x/a.css"><div id="cdn-notice" hidden></div><div x-cloak></div>'
		        '<script src="/v2/assets/app.js"></script><script src="https://x/npm/echarts@6/e.js"></script>')
		script = ("const LIBS = { echarts: 'ECharts' };\nwindow.addEventListener('load', function () {\n  Object.keys(LIBS);\n"
		          "  getComputedStyle(x).getPropertyValue('--tblr-primary');\n  const el = document.getElementById('cdn-notice');\n"
		          "  el.hidden = false;\n});\n")
		self.assertEqual(notice_problems(page, script), [])


if __name__ == "__main__":
	unittest.main()
