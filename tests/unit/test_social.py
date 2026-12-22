import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from plugins.deepark_companion import social
from plugins.deepark_companion.social import choose

class SocialTests(unittest.TestCase):
    def test_interjection_score_boundaries(self):
        values={'action':'interject','interest':.6,'value':.45,'interruption':.25}
        self.assertEqual(choose(self.decision(**values),['interject']),'interject')
        for key,value in [('interest',.599),('value',.449),('interruption',.251)]:
            self.assertEqual(choose(self.decision(**{**values,key:value}),['interject']),'skip')
        self.assertEqual(choose(self.decision(**{**values,'action':'idle'}),['idle']),'skip')
        self.assertEqual(choose(self.decision(**{**values,'action':'skip'}),['interject']),'skip')

    def test_observed_followup_decision_is_not_discarded(self):
        raw=self.decision(addressed=.65,interest=.5,value=.55,interruption=.3)
        self.assertEqual(choose(raw,['followup','interject']),'followup')

    def test_followup_still_requires_addressing_and_low_disruption(self):
        base=dict(addressed=.6,interest=0,value=0,interruption=.5)
        self.assertEqual(choose(self.decision(**base),['followup']),'followup')
        for key,value in [('addressed',.599),('interruption',.501)]:
            self.assertEqual(choose(self.decision(**{**base,key:value}),['followup']),'skip')
        self.assertEqual(choose(self.decision(**base),['interject']),'skip')
        self.assertEqual(choose(self.decision(**{**base,'action':'skip'}),['followup']),'skip')

    def test_answer_to_bot_question_does_not_need_information_value(self):
        raw=self.decision(addressed=.9,interest=.5,value=.3,interruption=.1)
        self.assertEqual(choose(raw,['followup']),'followup')
        self.assertEqual(choose(self.decision(action='interject',addressed=.9,interest=.9,value=.3,interruption=.1),['interject']),'skip')

    def decision(self,**kwargs):
        obj={'action':'followup','addressed':.9,'interest':.1,'value':.7,'interruption':.1};obj.update(kwargs)
        return json.dumps(obj)
    def test_directed_reply_does_not_require_high_interest(self):
        self.assertEqual(choose(self.decision(),['followup']),'followup')
    def test_high_interest_does_not_override_low_addressed_or_permission(self):
        self.assertEqual(choose(self.decision(addressed=.1,interest=1),['followup']),'skip')
        self.assertEqual(choose(self.decision(),['interject']),'skip')
    def test_interjection_requires_value_and_low_disruption(self):
        self.assertEqual(choose(self.decision(action='interject',interest=.9),['interject']),'interject')
        self.assertEqual(choose(self.decision(action='interject',interest=.9,interruption=.9),['interject']),'skip')
        self.assertEqual(choose(self.decision(action='interject',addressed=False,interest=.9),['interject']),'interject')
    def test_bad_output_fails_closed(self):
        for raw in ('YES','{}',self.decision(interest=True),self.decision(interest=float('nan')),self.decision(action='shell')):
            self.assertEqual(choose(raw,['followup']),'skip')

class DecisionDiagnosticsTests(unittest.TestCase):
    def test_rejections_are_distinguishable_without_echoing_model_text(self):
        base = dict(action='followup', addressed=.9, interest=.1, value=.7, interruption=.1)
        cases = [
            ('private model text', ['followup'], 'invalid_json'),
            ('[]', ['followup'], 'invalid_object'),
            (json.dumps({**base, 'action':'skip'}), ['followup'], 'model_skip'),
            (json.dumps(base), ['interject'], 'action_not_allowed'),
            (json.dumps({**base, 'addressed':.2}), ['followup'], 'below_threshold'),
            (json.dumps({**base, 'value':True}), ['followup'], 'invalid_scores'),
        ]
        self.assertTrue(callable(getattr(social, 'evaluate', None)))
        for raw, allowed, reason in cases:
            with self.subTest(reason=reason):
                action, detail = social.evaluate(raw, allowed)
                self.assertEqual(action, 'skip')
                self.assertEqual(detail['reason'], reason)
                self.assertNotIn('private model text', json.dumps(detail))

    def test_accepted_decision_reports_validated_scores(self):
        self.assertTrue(callable(getattr(social, 'evaluate', None)))
        action, detail = social.evaluate(json.dumps(dict(action='followup', addressed=True,
            interest=.1, value=.7, interruption=.1)), ['followup'])
        self.assertEqual(action, 'followup')
        self.assertEqual(detail['reason'], 'accepted')
        self.assertEqual(detail['scores'], [1, .1, .7, .1])

class ConversationContextTests(unittest.TestCase):
    def test_followup_keeps_bot_question_across_parallel_chatter(self):
        history = [{'subject':'alice','text':'帮我看看配队'},
                   {'subject':'@bot','text':'你主要卡费用还是输出？'}]
        history += [{'subject':'bob','text':'旁聊'} for _ in range(8)]
        history += [{'subject':'alice','text':'主要是费用'}]
        self.assertTrue(callable(getattr(social, 'decision_payload', None)))
        payload = social.decision_payload(history, ['followup'],
            {'current_sender':'alice', 'current_text':'主要是费用'})
        self.assertIn(history[1], payload['recent_messages'])
        self.assertEqual(payload['current_message'], {'subject':'alice','text':'主要是费用'})

    def test_collected_other_sender_does_not_replace_target(self):
        history = [{'subject':'@bot','text':'你卡哪里？'},
                   {'subject':'alice','text':'费用'},
                   {'subject':'bob','text':'明天吃啥'}]
        self.assertTrue(callable(getattr(social, 'decision_payload', None)))
        payload = social.decision_payload(history, ['followup'],
            {'current_sender':'alice', 'current_text':'费用','directed_elsewhere':False})
        self.assertEqual(payload['current_message']['subject'], 'alice')
        self.assertEqual(payload['current_message']['text'], '费用')
        self.assertEqual(payload['recent_messages'][-1]['subject'], 'bob')
        self.assertEqual(payload['allowed_actions'], ['followup','skip'])

    def test_missing_target_stays_missing_for_idle_decisions(self):
        self.assertTrue(callable(getattr(social, 'decision_payload', None)))
        payload = social.decision_payload([{'subject':'bob','text':'晚安'}], ['idle'])
        self.assertIsNone(payload['current_message'])
