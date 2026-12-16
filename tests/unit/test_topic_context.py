import json
import unittest
from plugins.deepark_topic_context.core import ProbeSchedule, TopicState, TopicStore

class TopicTests(unittest.TestCase):
    def test_same_tick_messages_keep_arrival_order_with_addressed_priority(self):
        state = TopicState(10)
        for mid in ("first", "second", "third"):
            state.observe(mid, "user", mid, 10)
        data = state.context(10, "third")
        self.assertEqual([row["id"] for row in data["messages"]], ["first", "second", "third"])
        self.assertEqual(data["messages"][-1]["relation"], "addressed")

    def add(self,s,i,topic="game",relation="main",user="a",at=None,text=None):
        now=i if at is None else at
        s.observe(str(i),user,text or "synthetic message "+str(i),now)
        self.assertTrue(s.apply(json.dumps({"messages":[{"id":str(i),"topic":topic,"relation":relation}]}),[str(i)],now))

    def test_asides_do_not_switch(self):
        s=TopicState(0)
        for i in range(5): self.add(s,i)
        self.add(s,5,"food","aside")
        self.add(s,6,"food","aside")
        self.assertEqual(s.topic,"game")
        self.assertTrue(any(m["relation"]=="aside" for m in s.context(6)["messages"]))

    def test_sustained_switch_and_old_topic_excluded(self):
        s=TopicState(0)
        self.add(s,0)
        for i in range(1,5): self.add(s,i,"food","candidate",user=str(i%2))
        self.assertEqual(s.topic,"food")
        self.assertEqual(s.context(5)["main_topic"],"food")
        self.assertIn("4",[m["id"] for m in s.context(5)["messages"]])

    def test_single_speaker_needs_four(self):
        s=TopicState(0); self.add(s,0)
        for i in range(1,4): self.add(s,i,"food","candidate")
        self.assertEqual(s.topic,"game")
        self.add(s,4,"food","candidate")
        self.assertEqual(s.topic,"food")

    def test_replay_and_duplicates(self):
        s=TopicState(0); self.add(s,0)
        self.assertFalse(s.observe("0","a","duplicate",1))
        raw=json.dumps({"messages":[{"id":"0","topic":"food","relation":"candidate"}]})
        for _ in range(10): s.apply(raw,["0"],2)
        self.assertEqual(s.topic,"game")

    def test_invalid_response_atomic(self):
        s=TopicState(0); s.observe("1","a","hello",0)
        for raw in ['bad','[]','{"messages":[{"id":"foreign","topic":"x","relation":"main"}]}']:
            self.assertFalse(s.apply(raw,["1"],1))
            self.assertEqual(s.topic,"")

    def test_mentions_keep_main(self):
        s=TopicState(0); self.add(s,0)
        self.add(s,1,"food","aside",text="please answer this")
        c=s.context(1,"1")
        self.assertEqual(c["main_topic"],"game")
        self.assertEqual(next(x for x in c["messages"] if x["id"]=="1")["relation"],"addressed")

    def test_budget_bounds(self):
        s=TopicState(0)
        for i in range(150): self.add(s,i,text="x"*2000,user=str(i%10))
        self.assertEqual(len(s.messages),96)
        c=s.context(149)
        self.assertLessEqual(sum(len(x["text"]) for x in c["messages"]),6000)
        self.assertLessEqual(c["metrics"]["estimated_idle_seconds"],900)

    def test_activity_adapts(self):
        quiet=TopicState(0); self.add(quiet,0)
        busy=TopicState(0)
        for i in range(20): self.add(busy,i,user=str(i%5))
        self.assertGreater(busy.metrics(20)["context_chars"],quiet.metrics(20)["context_chars"])
        self.assertLess(busy.metrics(20)["aside_weight"],quiet.metrics(20)["aside_weight"])

    def test_idle_expiry_and_isolation(self):
        store=TopicStore(max_sessions=2,ttl=60)
        a=store.get("a",0); self.add(a,0)
        self.assertEqual(store.get("b",1).topic,"")
        store.get("c",2)
        self.assertNotIn("a",store.sessions)
        self.assertEqual(store.get("b",100).topic,"")
        self.assertEqual(a.context(1000)["main_topic"],"")

    def test_probe_limits(self):
        budget = ProbeSchedule()
        self.assertTrue(budget.reserve("a", 0, hourly_limit=1))
        self.assertFalse(budget.reserve("a", 3599, hourly_limit=1))
        self.assertTrue(budget.reserve("a", 3600, hourly_limit=1))

    def test_single_busy_group_detects_switches_through_two_hours(self):
        budget = ProbeSchedule()
        state = TopicState(0)
        calls = []
        switches = {660: "tea", 1800: "music", 3300: "dinner"}
        expected = "game"
        for now in range(0, 7201, 10):
            expected = switches.get(now, expected)
            state.observe(str(now), str(now % 3), expected, now)
            if budget.reserve("a", now):
                calls.append(now)
                rows = [{"id": m.id, "topic": m.text, "relation": "main"}
                        for m in state.pending()]
                state.apply(json.dumps({"messages": rows}), [m["id"] for m in rows], now)
            if now-120 in switches:
                self.assertEqual(state.topic, expected)
        self.assertEqual(calls[:3], [0, 10, 20])
        self.assertLessEqual(max(b-a for a,b in zip(calls,calls[1:])), 180)
        for end in calls:
            self.assertLessEqual(sum(end-3600 < t <= end for t in calls), 60)

    def test_global_pacing_and_capacity_across_groups(self):
        budget = ProbeSchedule()
        calls = []
        for now in range(7200):
            if budget.reserve(str(now % 7), now):
                calls.append(now)
        self.assertEqual(calls[:3], [0, 1, 2])
        # The first refill belongs to the oldest waiter on its next event.
        self.assertEqual(calls[3], 31)
        # At hourly rollover the chosen group may need one more 7-second arrival cycle.
        self.assertLessEqual(max(b-a for a,b in zip(calls,calls[1:])), 90 + 7)
        for end in calls:
            self.assertLessEqual(sum(end-3600 < t <= end for t in calls), 120)

    def test_simultaneously_active_groups_each_receive_regular_probes(self):
        budget = ProbeSchedule()
        calls = {group: [] for group in "abc"}
        for second in range(0, 7200, 10):
            for offset, group in enumerate(calls):
                now = second + offset / 10
                if budget.reserve(group, now):
                    calls[group].append(now)
        for times in calls.values():
            gaps = [b-a for a,b in zip([0, *times], [*times, 7200])]
            self.assertLessEqual(max(gaps), 180)
        all_calls = sorted(t for times in calls.values() for t in times)
        for end in all_calls:
            self.assertLessEqual(sum(end-3600 < t <= end for t in all_calls), 120)

    def test_idle_waiter_releases_priority(self):
        budget = ProbeSchedule()
        for group in "abc":
            self.assertTrue(budget.reserve(group, 0))
        self.assertFalse(budget.reserve("quiet", 20))
        self.assertFalse(budget.reserve("active", 30))
        self.assertTrue(budget.reserve("quiet", 30.1))
        self.assertTrue(budget.reserve("active", 60))
        for group in ("gone1", "gone2", "gone3"):
            self.assertFalse(budget.reserve(group, 61))
        self.assertTrue(budget.reserve("active", 200))

    def test_quiet_groups_do_not_reserve_available_probes(self):
        budget = ProbeSchedule()
        for group in ("a", "b", "c"):
            self.assertTrue(budget.reserve(group, 0))
        for group in ("quiet1", "quiet2", "quiet3"):
            self.assertFalse(budget.reserve(group, 1))
        self.assertTrue(budget.reserve("active", 30))
        self.assertFalse(budget.reserve("active", 50))
        self.assertTrue(budget.reserve("quiet1", 60))

    def test_switch_promotes_only_current_votes(self):
        state = TopicState(0)
        self.add(state, 0, "game")
        self.add(state, 1, "tea", "candidate", user="old")
        self.add(state, 80, "game")
        self.add(state, 160, "game")
        for i in range(180, 183):
            self.add(state, i, "tea", "candidate", user=str(i % 2))
        context = state.context(182)
        self.assertEqual(context["main_topic"], "tea")
        self.assertEqual(context["metrics"]["participants"], 2)
        self.assertEqual({m["id"] for m in context["messages"] if m["relation"] == "main"},
                         {"180", "181", "182"})

    def test_candidate_vote_can_expire_while_classifier_is_in_flight(self):
        state = TopicState(0)
        self.add(state, 0, "game")
        self.add(state, 1, "tea", "candidate", user="a")
        self.add(state, 100, "tea", "candidate", user="b")
        state.observe("third", "a", "tea question", 120)
        rows = [{"id": "third", "topic": "tea", "relation": "candidate"}]
        self.assertTrue(state.apply(json.dumps({"messages": rows}), ["third"], 122))
        self.assertEqual(state.topic, "game")

    def test_returning_to_a_topic_does_not_revive_its_earlier_main_messages(self):
        state = TopicState(0)
        self.add(state, 0, "game", user="previous")
        for i in range(1, 4):
            self.add(state, i, "tea", "candidate", user=str(i % 2))
        for i in range(4, 7):
            self.add(state, i, "game", "candidate", user=str(i % 2))
        context = state.context(6)
        self.assertEqual(context["main_topic"], "game")
        self.assertEqual(context["metrics"]["participants"], 2)
        self.assertEqual({m["id"] for m in context["messages"] if m["relation"] == "main"},
                         {"4", "5", "6"})

    def test_candidate_needs_a_live_vote_in_both_outputs(self):
        state = TopicState(0)
        self.add(state, 0)
        self.add(state, 1, "tea", "candidate", text="synthetic tea aside")
        self.assertEqual(state.context(121)["candidate_topic"], "tea")
        self.assertEqual(state.context(122)["candidate_topic"], "")
        state.observe("pending", "b", "synthetic follow-up", 122)
        self.assertEqual(state.payload()["candidate_topic"], "")
        aside = next(m for m in state.context(122)["messages"] if m["id"] == "1")
        self.assertEqual(aside["relation"], "aside")
        focus = state.context(122, "1")
        self.assertTrue(any(m["text"] == "synthetic tea aside" and m["relation"] == "addressed"
                            for m in focus["messages"]))

    def test_candidate_disappears_when_votes_roll_over(self):
        state = TopicState(0)
        self.add(state, 0)
        self.add(state, 1, "tea", "candidate")
        for i in range(2, 8):
            self.add(state, i)
        self.assertEqual(state.context(7)["candidate_topic"], "")
        self.assertEqual(state.payload()["candidate_topic"], "")

    def test_sparse_candidate_does_not_accumulate(self):
        s=TopicState(0); self.add(s,0)
        for i in range(1,6):
            self.add(s,2*i-1,at=i*150-75)
            self.add(s,2*i,"food","candidate",at=i*150,user=str(i%2))
        self.assertEqual(s.topic,"game")

    def test_first_message_after_expiry_starts_fresh(self):
        state = TopicState(0)
        self.add(state, 0)
        self.add(state, 1, "tea", "candidate")
        now = state.idle_until + 1
        state.observe("noise", "a", "ha", now)
        payload = state.payload()
        self.assertEqual((payload["main_topic"],payload["candidate_topic"],payload["recent_context"]), ("","",[]))
        row = {"id": "noise", "topic": "", "relation": "noise"}
        state.apply(json.dumps({"messages":[row]}), ["noise"], now)
        self.assertEqual(state.topic, "")
        self.add(state, 2, "music", at=now+1)
        self.assertEqual(state.context(now+1)["main_topic"], "music")
        self.assertEqual({m.id for m in state.messages}, {"noise", "2"})

    def test_long_aside_gets_reserved_context(self):
        s=TopicState(0)
        for i in range(20): self.add(s,i,text="main"*250,user=str(i%4))
        self.add(s,20,"food","aside",text="aside"*200)
        context=s.context(20)
        aside=next(m for m in context["messages"] if m["id"]=="20")
        self.assertGreater(len(aside["text"]),0)
        self.assertTrue(any(m["relation"]=="main" for m in context["messages"]))
        self.assertLessEqual(sum(len(m["text"]) for m in context["messages"]),context["metrics"]["context_chars"])

    def test_expired_pending_text_is_not_submitted_as_new_evidence(self):
        state = TopicState(0)
        state.observe("old-a", "user-a", "old topic", 0)
        state.observe("old-b", "user-b", "old topic", 1)
        state.observe("fresh", "user-a", "new message", 122)
        self.assertFalse(state.should_defer(122))
        self.assertEqual([m["id"] for m in state.payload(122)["messages"]], ["fresh"])
        self.assertTrue(all(m.relation == "aside" for m in list(state.messages)[:2]))

    def test_pending_backlog_does_not_replay_old_switches(self):
        s=TopicState(0)
        for i in range(20): s.observe(str(i),'a','text',i)
        self.assertEqual([m.id for m in s.pending()],[str(i) for i in range(12,20)])
        self.assertTrue(all(m.relation=='aside' for m in list(s.messages)[:12]))

    def test_idle_deadline_is_not_shortened_by_expiring_metric_window(self):
        s=TopicState(0)
        for i in range(20):self.add(s,i,user=str(i))
        deadline=s.idle_until
        self.assertGreater(deadline,400)
        self.assertEqual(s.context(350)['main_topic'],'game')
        self.assertEqual(s.context(deadline+1)['main_topic'],'')

    def test_busy_topic_requires_more_switch_evidence(self):
        s=TopicState(0)
        for i in range(8):self.add(s,i,user=str(i%4))
        for i in range(8,11):self.add(s,i,'food','candidate',user=str(i%2))
        self.assertEqual(s.topic,'game')
        self.add(s,11,'food','candidate',user='b')
        self.assertEqual(s.topic,'food')
