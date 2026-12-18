import hashlib
import http.client
import json
import re
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser

from . import tables
from .catalog import Entry


SITES = {"arknights": "https://ak.hypergryph.com/news",
         "endfield": "https://endfield.hypergryph.com/news"}
AKE = "https://data.akedata.wiki"
AK_REPO = "Kengxxiao/ArknightsGameData"
LIMIT = 28 * 1024 * 1024


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "DeepArk-GameKnowledge/0.1"})
    with urllib.request.build_opener(Direct()).open(request, timeout=25) as response:
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT or response.status != 200:
            raise ValueError("unexpected response")
        return data.decode("utf-8-sig")


class NewsPage(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.payload = []
        self.paragraphs = []
        self.active = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in ("p", "h2", "h3", "h4", "li", "script"):
            self.active = tag
        if tag == "br":
            self.paragraphs.append("\n")

    def handle_endtag(self, tag):
        if tag == self.active:
            self.active = None
            if tag != "script":
                self.paragraphs.append("\n")

    def handle_data(self, data):
        if self.active == "script":
            prefix = "self.__next_f.push("
            if data.startswith(prefix):
                values = json.loads(data[len(prefix):].rstrip(");"))
                if len(values) == 2 and values[0] == 1 and isinstance(values[1], str):
                    self.payload.append(values[1])
        elif self.active:
            self.paragraphs.append(data)

    def field(self, name):
        payload = "".join(self.payload)
        key = re.search(re.escape(json.dumps(name)) + r"\s*:\s*", payload)
        if not key:
            raise ValueError("missing article data")
        return json.JSONDecoder().raw_decode(payload, key.end())[0]


def notices(game, fetch, previous):
    base = SITES[game]
    page = NewsPage(fetch(base))
    items = page.field("LATEST")["list"] if game == "arknights" else page.field("bulletins")
    items = sorted(items, key=lambda x: x["displayTime"], reverse=True)[:6]
    if not items:
        raise ValueError("empty news list")
    # 即使列表不变，每天也复查一次正文勘误。
    digest = str(int(time.time() // 86400)) + "-" + hashlib.sha256(
        json.dumps(items, sort_keys=True).encode()).hexdigest()[:16]
    if previous == digest:
        return digest, None
    entries = []
    for item in items:
        cid = item["cid"]
        if not re.fullmatch("[0-9]{1,16}", cid):
            raise ValueError("invalid notice id")
        url = base + "/" + cid
        article = NewsPage(fetch(url))
        meta = article.field("articleData" if game == "arknights" else "bulletin")
        content = re.sub(r"\n+", "\n", "".join(article.paragraphs)).strip()
        if meta["cid"] != cid or not content or not 0 < int(item["displayTime"]) < 4102444800:
            raise ValueError("invalid article")
        entries.append(Entry("公告 " + item["title"], content[:60000], url,
                             published=int(item["displayTime"])))
    return digest, entries


def game_data(game, fetch, previous):
    if game == "arknights":
        meta = json.loads(fetch(f"https://api.github.com/repos/{AK_REPO}/commits/master"))
        version = meta["sha"]
        if not re.fullmatch("[a-f0-9]{40}", version):
            raise ValueError("invalid revision")
        base = f"https://raw.githubusercontent.com/{AK_REPO}/{version}/zh_CN/gamedata/excel"
        url = f"https://github.com/{AK_REPO}/tree/{version}/zh_CN/gamedata/excel"
        parse = tables.arknights
    else:
        meta = json.loads(fetch(AKE + "/manifest.json"))
        version = meta["latest"]
        path = next(v["tableCfgPath"] for v in meta["versions"] if v["id"] == version)
        if not re.fullmatch(r"public/\d+(?:\.\d+){1,3}/[\d-]+/TableCfg", path) or len(version) > 80:
            raise ValueError("invalid table path")
        base = AKE + "/" + path
        url = AKE + "/manifest.json"
        parse = tables.endfield
    if version == previous:
        return version, None

    def table(name):
        obj = json.loads(fetch(f"{base}/{name}.json"))
        if not isinstance(obj, dict) or not obj:
            raise ValueError("invalid table")
        return obj

    entries = list(parse(table, url))
    required = ("档案", "集成战略") if game == "arknights" else ("档案", "教程", "配方")
    if not any(e.level for e in entries) or any(not any(k in e.title for e in entries) for k in required):
        raise ValueError("incomplete data")
    return version, entries


def refresh(catalog, interval, stop, warn, fetch=download):
    def checked(url):
        for delay in (0, 1, 3):
            if stop.wait(delay):
                raise InterruptedError
            try:
                return fetch(url)
            except (OSError, http.client.IncompleteRead) as exc:
                if isinstance(exc, urllib.error.HTTPError) and exc.code < 500:
                    raise
                if delay == 3:
                    raise

    for kind, loader in (("news", notices), ("data", game_data)):
        for game in SITES:
            if stop.is_set():
                return
            source = game + "_" + kind
            version, last, failed = catalog.state(source)
            if last and not failed and time.time() - last < interval:
                continue
            try:
                previous = "" if failed and kind == "data" else version
                revision, entries = loader(game, checked, previous)
                if stop.is_set():
                    return
                catalog.publish(source, revision, entries)
            except Exception as exc:
                if stop.is_set():
                    return
                catalog.failed(source)
                warn(source, type(exc).__name__)
