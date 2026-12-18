import re

from .catalog import Entry


def clean(text):
    return re.sub(r"<[^<>\n]{0,90}>", "", text or "").strip()


def number(value):
    return format(value, ".7g")


def render(row):
    values = {}
    for entry in row["blackboard"]:
        key, value = entry["key"].lower(), entry["value"]
        values[key] = value if values.get(key, value) == value else None

    def fill(match):
        negative, key, fmt = match.groups()
        value = values.get(key.lower())
        if not isinstance(value, (int, float)):
            return "（参数待核实）"
        if negative:
            value = -value
        return number(value * 100) + "%" if fmt and "%" in fmt else number(value)

    return re.sub(r"\{(-?)([^:{}]+)(?::([^{}]+))?\}", fill, clean(row["description"]))


JOBS = dict(CASTER="术师", TANK="重装", SUPPORT="辅助", WARRIOR="近卫",
            PIONEER="先锋", MEDIC="医疗", SPECIAL="特种", SNIPER="狙击")


def arknights(table, url):
    people = table("character_table")
    patch = table("char_patch_table")
    skills = table("skill_table")
    handbook = table("handbook_info_table")["handbookDict"]
    # 转职形态共用基础档案，NPC 档案没有可用干员记录。
    playable = {cid for cid, char in people.items()
                if cid.startswith("char_") and not char.get("isNotObtainable")}
    if not playable.issubset(handbook) or any(cid.startswith("char_") and cid not in people for cid in handbook):
        raise ValueError("inconsistent operator and handbook tables")
    people.update(patch["patchChars"])
    if any(cid not in people for info in patch.get("infos", {}).values() for cid in info["tmplIds"]):
        raise ValueError("missing operator form")
    for cid, char in people.items():
        if not cid.startswith("char_") or char.get("isNotObtainable"):
            continue
        name = char["name"]
        title = f'{name} {JOBS[char["profession"]]}'
        trait = clean(char["description"])
        info = [f'{char["rarity"].split("_")[-1]}星 ' + (trait if "{" not in trait else ""),
                "基础面板（不含信赖、潜能和模组）"]
        for phase, stage in enumerate(char["phases"]):
            frame = stage["attributesKeyFrames"][-1]
            a = frame["data"]
            info.append(f'精{phase} Lv{frame["level"]} 生命{a["maxHp"]} 攻击{a["atk"]} '
                        f'防御{a["def"]} 法抗{a["magicResistance"]} 费用{a["cost"]} 阻挡{a["blockCnt"]}')
        yield Entry(title + " 面板", "\n".join(info), url)
        for index, skill in enumerate(char["skills"]):
            if not skill["skillId"]:
                continue
            levels = skills[skill["skillId"]]["levels"]
            if not levels:
                raise ValueError("missing skill levels")
            for lv, row in enumerate(levels, 1):
                sp = row["spData"]
                label = f"{lv}级" if lv <= 7 else "专" + "一二三"[lv - 8]
                head = f'{title} {"一二三"[index]}技能 {row["name"]} {label}'
                body = [render(row), f'初始技力{sp["initSp"]} 消耗技力{sp["spCost"]}']
                if row["duration"] > 0:
                    body.append(f'持续{number(row["duration"])}秒')
                yield Entry(head, "\n".join(body), url, lv, lv == len(levels))
        for part in handbook.get(cid, {}).get("storyTextAudio", []):
            for story in part["stories"]:
                body = clean(story["storyText"])
                if body:
                    yield Entry(f'{name} 档案 {part["storyTitle"]}', body, url)
    del people, skills, handbook
    rogue = table("roguelike_topic_table")
    for topic_id, topic in rogue["topics"].items():
        detail = rogue["details"][topic_id]
        head = "集成战略 " + topic["name"]
        yield Entry(head, clean(topic["lineText"]), url)
        for item in detail["items"].values():
            if item["id"] not in detail["relics"] or not item["usage"]:
                continue
            kind = "分队" if item["type"] == "BAND" else "藏品"
            body = "\n".join(clean(item[k]) for k in ("usage", "unlockCondDesc", "description") if item.get(k))
            yield Entry(f'{head} {kind} {item["name"]}', body, url)
        for stage in detail["stages"].values():
            if stage["description"]:
                yield Entry(f'{head} 关卡 {stage["name"]}', clean(stage["description"]), url)


GROUPS = {0: "普通攻击", 1: "战技", 2: "终结技", 3: "连携技"}


def endfield(table, url):
    texts = table("I18nTextTable_CN")

    def label(obj):
        if isinstance(obj, str):
            return clean(obj)
        return clean(texts.get(str(obj["id"])) or obj["text"])

    growth = table("CharGrowthTable")
    patches = table("SkillPatchTable")
    people = table("CharacterTable")
    if people.keys() != growth.keys():
        raise ValueError("inconsistent character and growth tables")
    for cid, char in people.items():
        name = label(char["name"])
        if not name or not growth[cid]["skillGroupMap"]:
            raise ValueError("incomplete character")
        yield Entry(name + " 资料", f'{char["rarity"]}星 {char["engName"]} {char["department"]}', url)
        for record in char["profileRecord"]:
            body = label(record["recordDesc"])
            if body:
                yield Entry(f'{name} 档案 {label(record["recordTitle"])}', body, url)
        for group in growth[cid]["skillGroupMap"].values():
            kind = GROUPS.get(group["skillGroupType"], "")
            head = f'{name} {kind} {label(group["name"])} 技能'
            stats = {}
            params = {}
            if not group["skillIdList"]:
                raise ValueError("missing skill references")
            for sid in group["skillIdList"]:
                levels = patches[sid]["SkillPatchDataBundle"]
                if not levels:
                    raise ValueError("missing skill levels")
                for row in levels:
                    parts = stats.setdefault(row["level"], [])
                    params.setdefault(row["level"], []).extend(row["blackboard"])
                    for sub in row["subDescDataList"]:
                        key = label(sub["name"])
                        if key and sub["desc"]:
                            parts.append(key + " " + clean(sub["desc"]))
                    if row["coolDown"] > 0:
                        parts.append(f'冷却{number(row["coolDown"])}秒')
            for lv, parts in stats.items():
                desc = render({"description": label(group["desc"]), "blackboard": params[lv]})
                body = desc + "\n" + "，".join(dict.fromkeys(parts))
                yield Entry(f"{head} {lv}级", body, url, lv, lv == max(stats))
    del growth, patches, people
    for page in table("WikiTutorialPageTable").values():
        title, body = label(page["title"]), label(page["content"])
        if title and body:
            yield Entry("教程 " + title, body, url)

    items = {i: label(item["name"]) for i, item in table("ItemTable").items()}
    machines = {i: label(m["name"]) for i, m in table("FactoryBuildingTable").items()}

    def materials(groups):
        return " + ".join(" / ".join(f'{items.get(x["id"]) or x["id"]}×{x["count"]}'
                                       for x in g["group"]) for g in groups)

    for recipe in table("FactoryMachineCraftTable").values():
        inputs = materials(recipe["ingredients"])
        outputs = materials(recipe["outcomes"])
        machine = machines.get(recipe["machineId"])
        if inputs and outputs and machine:
            yield Entry(f"配方 {outputs} {machine}", f"{inputs} → {outputs}", url)
