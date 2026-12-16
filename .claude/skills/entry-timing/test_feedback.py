"""Тесты обратной связи из Telegram — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_feedback.py -v"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import feedback as fb  # noqa: E402

UPS = [{"update_id": 1, "message": {"message_id": 10, "date": 1765811460, "chat": {"id": 42}, "text": "взял AVGO 365C 31.12 ×10 по 12.60"}},
       {"update_id": 2, "message": {"message_id": 11, "date": 1765811520, "chat": {"id": 99}, "text": "чужой чат"}},
       {"update_id": 3, "message": {"message_id": 12, "date": 1765811580, "chat": {"id": 42}, "text": "пульс опоздал",
                                    "reply_to_message": {"text": "📊 Пульс 10:12 ET · 22:12 +07 …"}}},
       {"update_id": 4, "message": {"message_id": 13, "date": 1765811600, "chat": {"id": 42}, "sticker": {}}}]


class Feedback(unittest.TestCase):
    def test_keep_only_own_chat_text_with_reply_context(self):
        got = fb.keep(UPS, "42")
        self.assertEqual([g["id"] for g in got], [10, 12])
        self.assertEqual(got[1]["reply_to"], "📊 Пульс 10:12 ET · 22:12 +07 …")
        self.assertNotIn("reply_to", got[0])


if __name__ == "__main__":
    unittest.main()
