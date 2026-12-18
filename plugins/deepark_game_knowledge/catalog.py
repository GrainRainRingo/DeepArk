import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class Entry:
    title: str
    body: str
    url: str
    level: int = 0
    maximum: bool = True
    published: int = 0


def normalize(text):
    return unicodedata.normalize("NFKC", text).lower().strip()


CATEGORIES = {"一技能", "二技能", "三技能", "技能", "战技", "普通攻击", "连携技", "终结技",
              "基础档案", "档案", "配方", "面板", "教程", "公告", "集成战略"}


def terms_for(query, game):
    query = normalize(query)
    if not query or len(query) > 80:
        raise ValueError("请提供 1 至 80 字的关键词")
    query = re.sub(r"^(?:明日方舟[：:]?)?(?:终末地)?\s*", "", query)
    query = re.sub(r"最新(?:公告|版本|玩法|消息|更新)?", "公告", query)
    query = query.replace("肉鸽", " 集成战略 ").replace("普攻", "普通攻击")
    query = re.sub(r"([一二三123])技能", lambda m: " " + "一二三"["123一二三".index(m[1]) % 3] + "技能 ", query)
    level = 0
    panel = ""
    match = re.search(r"专([一二三123])|lv\.?\s*(\d+)级?|(\d+)级", query)
    if match and "面板" in query and not match[1]:
        # 面板只收录各阶段满级数据。阶段和等级必须出现在同一行。
        panel = f"lv{int(match[2] or match[3])} "
        query = query[:match.start()] + " " + query[match.end():]
        phase = re.search(r"精(?:英)?([012零一二])", query)
        if phase:
            panel = f'精{"012零一二".index(phase[1]) % 3} ' + panel
            query = query[:phase.start()] + " " + query[phase.end():]
    elif match:
        highest = 10 if game == "arknights" else 12
        level = highest - 2 + "123一二三".index(match[1]) % 3 if match[1] else int(match[2] or match[3])
        if not 1 <= level <= highest:
            raise ValueError("技能等级超出范围")
        query = query[:match.start()] + " " + query[match.end():]
    query = re.sub(r"(连携技|战技|终结技|普通攻击|基础档案|档案|配方|教程|公告|面板|(?<![一二三])技能)", r" \1 ", query)
    terms = list(dict.fromkeys(query.split()))
    if panel:
        terms.append(panel)
    if level and not any("技能" in x for x in terms):
        terms.append("技能")
    if not terms or len(terms) > 8:
        raise ValueError("请提供 1 至 8 个关键词")
    return terms, level


def stamp(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def category(title, level):
    if level:
        return "技能"
    for prefix in ("配方", "教程", "公告", "集成战略"):
        if title.startswith(prefix + " "):
            return prefix
    return "档案" if " 档案 " in title else "角色"


class Catalog:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sources (
                    source TEXT PRIMARY KEY, version TEXT, checked INTEGER, failed INTEGER DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS docs (
                    source TEXT, title TEXT, body TEXT, url TEXT, level INTEGER,
                    maximum INTEGER, published INTEGER, heading TEXT, content TEXT
                );
                CREATE INDEX IF NOT EXISTS lookup ON docs(source, maximum, level);
            """)
            # 旧库缺少档案形态标识，配方也可能含内部 ID。保留原数据直到重建成功。
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                with db:
                    db.execute("UPDATE sources SET failed=1 WHERE source IN ('arknights_data','endfield_data')")
                    db.execute("PRAGMA user_version=1")

    def state(self, source):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT version,checked,failed FROM sources WHERE source=?",
                              (source,)).fetchone() or ("", 0, 0)

    def failed(self, source):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO sources VALUES (?, '', 0, 1)
                          ON CONFLICT(source) DO UPDATE SET failed=1""", (source,))

    def publish(self, source, version, entries):
        # 每个来源单独提交，下载和解析期间旧版本仍可读。
        with closing(sqlite3.connect(self.path)) as db, db:
            if entries is not None:
                if not entries:
                    raise ValueError("empty snapshot")
                db.execute("BEGIN IMMEDIATE")
                previous = Counter(category(title, level) for title, level in
                                   db.execute("SELECT title,level FROM docs WHERE source=?", (source,)))
                incoming = Counter(category(e.title, e.level) for e in entries)
                # 分类别比较，避免教程增长掩盖角色或技能表截断。
                if any(incoming[kind] * 5 <= count * 4 for kind, count in previous.items()):
                    raise ValueError("snapshot category shrank by at least 20%")
                db.execute("DELETE FROM docs WHERE source=?", (source,))
                db.executemany("INSERT INTO docs VALUES (?,?,?,?,?,?,?,?,?)", (
                    (source, e.title, e.body, e.url, e.level, e.maximum, e.published,
                     normalize(e.title).replace(" ", ""), normalize(e.body)) for e in entries
                ))
            db.execute("INSERT OR REPLACE INTO sources VALUES (?,?,?,0)",
                       (source, version, int(time.time())))

    def search(self, game, query, max_age):
        terms, level = terms_for(query, game)
        sources = (game + "_news", game + "_data")
        # 所有用户输入均用绑定参数，中文可在不分词的情况下做子串匹配。
        filters = ["d.source IN (?,?)", "level=?" if level else "maximum=1"]
        params = [*sources, *([level] if level else [])]
        for term in terms:
            if term in CATEGORIES:
                filters.append("instr(heading,?)")
                params.append(term)
            else:
                filters.append("(instr(heading,?) OR instr(content,?))")
                params.extend((term, term))
        score = "+".join("(instr(heading,?)>0)" for _ in terms)
        sql = f"""SELECT d.source,title,body,url,published,version,checked,failed
                  FROM docs d JOIN sources USING(source) WHERE {' AND '.join(filters)}
                  GROUP BY d.source,title,body,url,published
                  ORDER BY ({score}) DESC, instr(heading,?)=1 DESC, published DESC, min(d.rowid) LIMIT 32"""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(sql, [*params, *terms, terms[0]]).fetchall()
        found, grouped = [], {}
        for source, title, body, url, published, version, checked, failed in rows:
            positions = [normalize(body).find(t) for t in terms if t not in normalize(title).replace(" ", "")]
            start = max(0, max(positions, default=0) - 90) if len(body) > 550 else 0
            excerpt = body[start:start + 550]
            key = source, title, url, published
            if key in grouped:
                prior = grouped[key]
                combined = prior["excerpt"] + "\n\n" + excerpt
                if len(combined) <= 550:
                    prior["excerpt"] = combined
                    continue
            if len(found) == 5:
                continue
            item = dict(title=title[:140], excerpt=excerpt, url=url,
                        source="官网" if published else "社区数据表", version=version,
                        checked=stamp(checked), stale=bool(failed or time.time() - checked > max_age))
            if published:
                item["published"] = stamp(published)
            found.append(item)
            grouped[key] = item
        result = {"game": game, "results": found}
        if not found:
            result["status"] = {s: ("尚无快照" if not t else "更新失败或过期"
                                    if bad or time.time() - t > max_age else "无匹配")
                                for s in sources for _, t, bad in [self.state(s)]}
        return json.dumps(result, ensure_ascii=False)
