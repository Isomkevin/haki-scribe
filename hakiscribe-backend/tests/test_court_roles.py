"""Court role suggestions from a diarized transcript."""

from __future__ import annotations

import unittest

from app.services import court_roles


def seg(speaker, text, start):
    return {"speaker": speaker, "text": text, "start_ms": start}


HEARING = [
    seg("Speaker 4", "All rise. Calling the matter, ELC case number 112 of 2025.", 0),
    seg("Speaker 1", "Yes, counsel, let us have appearances.", 9000),
    seg("Speaker 2", "May it please Your Honour, I appear for the applicant, Wanjiku for the applicant.", 14000),
    seg("Speaker 3", "My Lord, Otieno, I appear for the respondent.", 21000),
    seg("Speaker 2", "With your leave My Lord, we pray that the application dated 3rd March be allowed.", 26000),
    seg("Speaker 3", "We oppose and pray for time to file a replying affidavit.", 40000),
    seg("Speaker 1", "The respondent shall file and serve within 14 days. The matter will be mentioned on 12th January. I so order.", 52000),
    seg("Speaker 5", "I swear by almighty God that the evidence I shall give is the truth.", 70000),
    seg("Speaker 5", "My name is Peter Kamau, I live in Thika and I work as a surveyor.", 76000),
]


class CourtRoleTests(unittest.TestCase):
    def test_full_hearing(self):
        out = court_roles.suggest(HEARING, room_mode="courtroom")
        self.assertEqual(out["Speaker 1"]["role"], "judge")
        self.assertEqual(out["Speaker 2"]["role"], "counsel_applicant")
        self.assertEqual(out["Speaker 3"]["role"], "counsel_respondent")
        self.assertEqual(out["Speaker 4"]["role"], "court_assistant")
        self.assertEqual(out["Speaker 5"]["role"], "witness")
        self.assertEqual(out["Speaker 2"]["confidence"], "high")
        # Every suggestion shows the line that justifies it.
        self.assertIn("appear for the applicant", out["Speaker 2"]["evidence"][0]["text"])
        self.assertEqual(out["Speaker 2"]["evidence"][0]["start_ms"], 14000)

    def test_evidence_is_cut_at_whole_words(self):
        out = court_roles.suggest(HEARING, room_mode="courtroom")
        quote = out["Speaker 4"]["evidence"][0]["text"]
        self.assertEqual(quote, "All rise. Calling the matter, ELC case number 112 of 2025.")
        long = "x " * 80 + "I appear for the applicant in this matter today " + "y " * 80
        snippet = court_roles._snippet(long, long.index("I appear"), long.index("I appear") + 30)
        self.assertTrue(snippet.startswith("…") and snippet.endswith("…"))
        self.assertNotIn("  ", snippet)

    def test_only_one_judge(self):
        lines = [
            seg("Speaker 1", "The matter is adjourned. I direct that the parties file submissions within 7 days.", 0),
            seg("Speaker 2", "The court directs that the file be placed before the Deputy Registrar.", 5000),
        ]
        out = court_roles.suggest(lines)
        self.assertEqual(sum(1 for s in out.values() if s["role"] == "judge"), 1)

    def test_weak_evidence_suggests_nothing(self):
        out = court_roles.suggest([seg("Speaker 1", "Thank you. Okay.", 0), seg("Speaker 2", "Yes.", 1000)])
        self.assertEqual(out, {})

    def test_meeting_uses_advocate_not_counsel(self):
        lines = [seg("Speaker 1", "I act for the plaintiff in this dispute and we will file submissions.", 0)]
        out = court_roles.suggest(lines, room_mode="meeting")
        self.assertEqual(out["Speaker 1"]["role"], "advocate")

    def test_kiswahili_forms(self):
        lines = [
            seg("Speaker 1", "Kesi itatajwa tarehe kumi na mbili. Mahakama inaamuru pande zote kuwasilisha.", 0),
            seg("Speaker 2", "Naapa kwa jina la Mungu kwamba nitasema ukweli.", 6000),
            seg("Speaker 3", "Si kweli mheshimiwa.", 9000),
        ]
        out = court_roles.suggest(lines)
        self.assertEqual(out["Speaker 1"]["role"], "judge")
        self.assertEqual(out["Speaker 2"]["role"], "witness")
        self.assertEqual(out["Speaker 3"]["role"], "accused")


if __name__ == "__main__":
    unittest.main()
