import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock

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

    def test_output_bounds_and_literal_queries(self):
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
