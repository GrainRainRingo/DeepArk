from contextlib import closing
import json
import sqlite3
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from plugins.deepark_game_knowledge.catalog import Catalog, Entry
from plugins.deepark_game_knowledge.sync import game_data, notices, refresh
from plugins.deepark_game_knowledge.tables import arknights, endfield, render


def page(data):
    payload = json.dumps([1, "x:" + json.dumps(data)])
    return f"<script>self.__next_f.push({payload})</script>"


class GameCatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Catalog(Path(tmp.name) / "sample.sqlite")
        self.db.publish("arknights_data", "a1", [
            Entry("甲 术师 二技能 7级", "属性 70", "a", 7, False),
            Entry("甲 术师 二技能 专三", "属性 100", "a", 10),
            Entry("集成战略 测试 分队", "效果", "a"),
        ])
        self.db.publish("endfield_data", "b1", [
            Entry("甲 战技 技能 12级", "属性 120", "b", 12),
            Entry("甲 终结技 技能 12级", "战技强化", "b", 12),
        ])

    def search(self, q, game="arknights"):
        return json.loads(self.db.search(game, q, 3600))["results"]

    def test_game_level_category_and_aliases(self):
        self.assertEqual(self.search("甲2技能")[0]["excerpt"], "属性 100")
        self.assertEqual(self.search("甲 二技能 Lv7")[0]["excerpt"], "属性 70")
        self.assertEqual(self.search("甲 二技能 专三")[0]["version"], "a1")
        self.assertEqual(self.search("甲战技专三", "endfield")[0]["excerpt"], "属性 120")
        self.assertEqual(len(self.search("甲战技", "endfield")), 1)
        self.assertFalse(self.search("甲 战技"))
        self.assertEqual(self.search("测试 肉鸽")[0]["excerpt"], "效果")

    def test_form_specific_profiles_do_not_merge(self):
        def operator(job):
            return dict(name="乙", profession=job, rarity="TIER_5", description="", phases=[], skills=[])

        shared = dict(storyText="共享资料", patchIdList=["char_1", "char_2"])
        medic = dict(storyText="医疗资料", patchIdList=["char_3"])
        data = dict(character_table={"char_1": operator("CASTER")}, skill_table={},
                    char_patch_table={"patchChars": {"char_2": operator("WARRIOR"), "char_3": operator("MEDIC")},
                                      "infos": {"char_1": {"tmplIds": ["char_1", "char_2", "char_3"]}}},
                    handbook_info_table={"handbookDict": {"char_1": {"storyTextAudio": [
                        dict(storyTitle="基础档案", stories=[shared, medic]),
                        dict(storyTitle="客观履历", stories=[dict(storyText="原有资料")])]}}},
                    roguelike_topic_table={"topics": {}})
        self.db = Catalog(self.db.path.with_name("forms.sqlite"))
        entries = list(arknights(data.__getitem__, "url"))
        entries.append(Entry("丙 档案 档案资料一", "乙的医疗基础", "url"))
        self.db.publish("arknights_data", "forms", entries)
        rows = self.search("乙 基础档案")
        self.assertEqual(len(rows), 2)
        for job in ("术师", "近卫", "医疗"):
            matches = self.search(f"乙 {job} 基础档案")
            self.assertEqual(len(matches), 1)
            self.assertIn(job, matches[0]["title"])
            self.assertEqual(matches[0]["excerpt"], "医疗资料" if job == "医疗" else "共享资料")
        self.assertEqual(self.search("乙 客观履历")[0]["excerpt"], "原有资料")
        medic["patchIdList"] = ["char_unknown"]
        with self.assertRaises(ValueError):
            list(arknights(data.__getitem__, "url"))

    def test_old_catalog_rebuilds_data_once_even_without_upstream_change(self):
        self.db = Catalog(self.db.path.with_name("upgrade.sqlite"))
        self.db.publish("arknights_data", "a1", [Entry("甲 档案", "旧资料", "url")])
        self.db.publish("endfield_data", "b1", [Entry("配方 产物", "旧资料", "url")])
        for game in ("arknights", "endfield"):
            self.db.publish(game + "_news", "n", [Entry("公告", "正文", "url", published=1)])
        with closing(sqlite3.connect(self.db.path)) as db:
            db.execute("PRAGMA user_version=0")
        self.db = Catalog(self.db.path)
        self.assertTrue(self.search("甲")[0]["stale"])
        self.assertFalse(self.search("公告")[0]["stale"])

        def rebuild(game, fetch, previous):
            self.assertEqual(previous, "")
            if game == "arknights":
                return "a1", [Entry("甲 术师 档案", "新资料", "url")]
            return "b1", [Entry("配方 产物", "新资料", "url")]

        with patch("plugins.deepark_game_knowledge.sync.game_data", side_effect=rebuild) as data:
            warn = Mock()
            fetch = Mock(side_effect=AssertionError("unexpected fetch"))
            refresh(self.db, 3600, threading.Event(), warn, fetch)
            refresh(Catalog(self.db.path), 3600, threading.Event(), warn, fetch)
            warn.assert_not_called()
            self.assertEqual(data.call_count, 2)
            self.assertEqual(self.search("甲 术师")[0]["excerpt"], "新资料")
            self.assertFalse(self.search("产物 配方", "endfield")[0]["stale"])

    def test_broken_recipe_dependencies_keep_last_good_snapshot(self):
        self.db = Catalog(self.db.path.with_name("recipes-rollback.sqlite"))
        self.db.publish("endfield_data", "good", [Entry("配方 产物", "原料", "old")])
        recipe = dict(machineId="m", ingredients=[dict(group=[dict(id="a", count=1)])],
                      outcomes=[dict(group=[dict(id="b", count=1)])])
        tables = dict(I18nTextTable_CN={"1": "原料", "2": "产物"}, CharacterTable={},
                      CharGrowthTable={}, SkillPatchTable={}, WikiTutorialPageTable={},
                      FactoryMachineCraftTable={"c": recipe}, FactoryBuildingTable={"m": dict(name="设备")})
        a = dict(name={"id": 1, "text": ""})
        b = dict(name={"id": 2, "text": ""})
        for items in ({"a": a}, {"b": b}, {"a": a, "b": dict(name={"id": 3, "text": ""})},
                      {"a": dict(name="  "), "b": b}, {"a": a, "b": dict(name="b")}):
            with self.subTest(items=items):
                tables["ItemTable"] = items

                def load(game, fetch, previous):
                    if game == "endfield":
                        return "bad", list(endfield(tables.__getitem__, "url"))
                    return "other", None

                warn = Mock()
                with patch("plugins.deepark_game_knowledge.sync.notices", return_value=("n", None)), \
                        patch("plugins.deepark_game_knowledge.sync.game_data", side_effect=load):
                    refresh(self.db, 0, threading.Event(), warn)
                warn.assert_called_once_with("endfield_data", "ValueError")
                row = self.search("产物 配方", "endfield")[0]
                self.assertEqual(row["version"], "good")
                self.assertEqual(row["excerpt"], "原料")
                self.assertTrue(row["stale"])

    def test_output_bounds_and_literal_queries(self):
        self.db = Catalog(self.db.path.with_name("bounds.sqlite"))
        self.db.publish("arknights_data", "a2", [
            Entry(f"角色{i}", "文" * 2000 + "关键字", "a") for i in range(10)
        ])
        results = self.search("关键字")
        self.assertEqual(len(results), 5)
        self.assertIn("关键字", results[0]["excerpt"])
        self.assertFalse(self.search("%"))
        for bad in ["", "x" * 81, "角色 13级"]:
            with self.assertRaises(ValueError):
                self.search(bad)

    def test_distinct_bodies_with_same_heading_and_repeated_duplicates(self):
        self.db = Catalog(self.db.path.with_name("recipes.sqlite"))
        self.db.publish("endfield_data", "v1", [
            Entry("配方 产品×1 设备", "原料甲×1 → 产品×1", "b")
        ] * 40 + [
            Entry("配方 产品×1 设备", "原料乙×1 → 产品×1", "b"),
            Entry("教程 终结技", "如何施放", "b"),
            Entry("教程 终结技", "如何获得能量", "b"),
        ])
        recipes = self.search("产品 配方", "endfield")
        text = "\n".join(r["excerpt"] for r in recipes)
        self.assertEqual(text.count("原料甲"), 1)
        self.assertIn("原料乙", text)
        tips = self.search("终结技 教程", "endfield")
        self.assertIn("如何施放", str(tips))
        self.assertIn("如何获得能量", str(tips))

    def test_panel_level_belongs_to_the_requested_phase(self):
        self.db = Catalog(self.db.path.with_name("panel.sqlite"))
        self.db.publish("arknights_data", "a", [
            Entry("甲 术师 面板", "精1 Lv70 生命700\n精2 Lv80 生命900", "a")
        ])
        for level in ("Lv80", "80级", "lv. 80"):
            self.assertIn("生命900", self.search("甲 术师 精2 面板 " + level)[0]["excerpt"])
        self.assertFalse(self.search("甲 术师 精1 面板 Lv80"))
        self.assertFalse(self.search("甲 面板 Lv8"))
        with self.assertRaises(ValueError):
            self.search("甲 技能 Lv80")

    def test_shrinking_source_retains_previous_snapshot_and_marks_stale(self):
        self.db = Catalog(self.db.path.with_name("shrink.sqlite"))
        skills = [Entry(f"甲{i} 技能", "旧版", "b", 1) for i in range(10)]
        notes = [Entry(f"教程 {i}", "正文", "b") for i in range(100)]
        self.db.publish("endfield_data", "good", skills + notes)
        for sample in (skills[:1] + notes, skills[:1] + notes[:1]):
            warn = Mock()
            with patch("plugins.deepark_game_knowledge.sync.notices", return_value=("n", [notes[0]])), \
                    patch("plugins.deepark_game_knowledge.sync.game_data", side_effect=[
                        ("ok", skills), ("bad", sample)]):
                refresh(self.db, 0, threading.Event(), warn)
            warn.assert_called_once_with("endfield_data", "ValueError")
            row = self.search("甲9", "endfield")[0]
            self.assertEqual(row["version"], "good")
            self.assertTrue(row["stale"])
        self.db.publish("endfield_data", "fixed", skills[:-1] + notes)
        self.assertFalse(self.search("甲1", "endfield")[0]["stale"])

    def test_rollback_and_source_isolation(self):
        with self.assertRaises(AttributeError):
            self.db.publish("arknights_data", "broken", [Entry("新", "1", "a"), None])
        self.assertEqual(self.search("甲")[0]["version"], "a1")
        self.db.failed("arknights_data")
        self.assertTrue(self.search("甲")[0]["stale"])
        self.assertFalse(self.search("甲", "endfield")[0]["stale"])
        self.db.publish("arknights_data", "a1", None)
        self.assertFalse(self.search("甲")[0]["stale"])

    def test_unchanged_snapshots_do_not_refetch(self):
        for game in ("arknights", "endfield"):
            self.db.publish(game + "_news", "n", [Entry("公告", "内容", "site", published=10)])
        fetch = Mock(side_effect=ValueError)
        warn = Mock()
        refresh(self.db, 3600, threading.Event(), warn, fetch)
        fetch.assert_not_called()
        self.db.failed("endfield_news")
        refresh(self.db, 3600, threading.Event(), warn, fetch)
        warn.assert_called_once_with("endfield_news", "ValueError")
        self.assertEqual(fetch.call_count, 1)
        self.assertTrue(self.search("最新公告", "endfield")[0]["stale"])
        self.assertFalse(self.search("最新公告")[0]["stale"])

    def test_untrusted_paths_and_version_pinning(self):
        bad = {"latest": "v", "versions": [{"id": "v", "tableCfgPath": "../other"}]}
        fetch = Mock(return_value=json.dumps(bad))
        with self.assertRaises(ValueError):
            game_data("endfield", fetch, "")
        fetch.assert_called_once()
        fetch = Mock(return_value=json.dumps({"sha": "a" * 40}))
        self.assertEqual(game_data("arknights", fetch, "a" * 40), ("a" * 40, None))
        fetch.assert_called_once()

    def test_official_sources_and_article_identity(self):
        item = {"cid": "0012", "title": "活动", "displayTime": 123}
        for game, index, detail in [
            ("arknights", {"LATEST": {"list": [item]}}, "articleData"),
            ("endfield", {"bulletins": [item]}, "bulletin"),
        ]:
            fetch = Mock(side_effect=[page(index), page({detail: item}) + "<p>活动<b>奖励</b></p>"])
            version, entries = notices(game, fetch, "")
            self.assertEqual(entries[0].body, "活动奖励")
            self.assertTrue(entries[0].url.endswith("/0012"))
            self.assertIsNone(notices(game, lambda _: page(index), version)[1])
            with self.assertRaises(ValueError):
                notices(game, Mock(side_effect=[page(index), page({detail: {"cid": "3"}}) + "<p>x</p>"]), "")


class GameTableTests(unittest.TestCase):
    def test_endfield_character_and_growth_keys_must_match(self):
        data = dict(I18nTextTable_CN={}, CharacterTable={}, CharGrowthTable={"missing": {}},
                    SkillPatchTable={}, WikiTutorialPageTable={}, ItemTable={},
                    FactoryBuildingTable={}, FactoryMachineCraftTable={})
        with self.assertRaises(ValueError):
            list(endfield(data.__getitem__, "url"))

    def test_missing_operator_referenced_by_handbook(self):
        data = dict(character_table={}, char_patch_table={"patchChars": {}}, skill_table={},
                    handbook_info_table={"handbookDict": {"char_1": {}}},
                    roguelike_topic_table={"topics": {}})
        with self.assertRaises(ValueError):
            list(arknights(data.__getitem__, "url"))

    def test_skill_rendering(self):
        row = dict(description="<@x>{ATK:0%}</> {-atk} {unknown}",
                   blackboard=[dict(key="atk", value=.125)])
        self.assertEqual(render(row), "12.5% -0.125 （参数待核实）")

    def test_arknights_skill_and_rogue(self):
        char = dict(name="甲", profession="CASTER", rarity="TIER_5", description="说明",
                    phases=[], skills=[dict(skillId="test")])
        row = dict(name="技能名", duration=5, spData=dict(spCost=10, initSp=2),
                   description="倍率{a:0%}", blackboard=[dict(key="a", value=1.5)])
        data = dict(character_table={}, char_patch_table={"patchChars": {"char_1": char}},
                    skill_table={"test": {"levels": [row]}}, handbook_info_table={"handbookDict": {}},
                    roguelike_topic_table={"topics": {"r": dict(name="主题", lineText="故事")},
                                           "details": {"r": dict(items={}, stages={})}})
        result = list(arknights(data.__getitem__, "url"))
        self.assertIn("甲 术师 一技能", result[1].title)
        self.assertIn("倍率150%", result[1].body)
        self.assertIn("集成战略 主题", result[-1].title)

    def test_endfield_localization_and_recipes(self):
        ref = {"id": -1234567890123456789, "text": ""}
        skill = dict(name="招式", desc="命中{n}次", skillGroupType=1, skillIdList=["s"])
        patch = dict(level=12, coolDown=10, blackboard=[dict(key="n", value=3)],
                     subDescDataList=[dict(name="倍率", desc="128%")])
        craft = dict(machineId="m", ingredients=[dict(group=[dict(id="a", count=1)])],
                     outcomes=[dict(group=[dict(id="b", count=2)])])
        data = dict(I18nTextTable_CN={str(ref["id"]): "角色"},
                    CharacterTable={"c": dict(name=ref, engName="test", department="", rarity=5, profileRecord=[])},
                    CharGrowthTable={"c": {"skillGroupMap": {"a": skill}}},
                    SkillPatchTable={"s": {"SkillPatchDataBundle": [patch]}}, WikiTutorialPageTable={},
                    ItemTable={"a": dict(name="输入"), "b": dict(name="输出")},
                    FactoryBuildingTable={"m": dict(name="设备")}, FactoryMachineCraftTable={"c": craft})
        result = list(endfield(data.__getitem__, "url"))
        self.assertIn("角色 战技", result[1].title)
        self.assertIn("命中3次", result[1].body)
        self.assertIn("倍率 128%", result[1].body)
        self.assertEqual(result[-1].body, "输入×1 → 输出×2")
