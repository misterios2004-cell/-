import json
import tempfile
import unittest
from pathlib import Path

from attestation import integrity
from attestation import logic as L
from attestation.db import ST_DONE, Database


def make_db(tmp):
    db = Database(Path(tmp) / "t.db")
    db.actor = "комиссия"
    eid = db.save_employee({"full_name": "Тестов Т. Т.", "position": "Ученик", "level": 1, "level_date": "2025-01-01",
                            "admissions": "", "next_attestation": "", "notes": "", "active": 1})
    return db, eid


def approve(db, eid):
    aid = db.create_attempt(eid, "U1-U2", "exam", L.build_attempt("U1-U2"))
    db.update_attempt(aid, data=db.attempt(aid)["data"], status=ST_DONE)
    db.log("protocol_approved", employee_id=eid, attempt_id=aid,
           ref_hash=integrity.data_hash(db.attempt(aid)["data"]))
    return aid


class SecurityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db, self.eid = make_db(self.tmp.name)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_bank_intact(self):
        self.assertTrue(integrity.bank_intact())

    def test_clean_db_verifies(self):
        approve(self.db, self.eid)
        self.db.log("training", "x", employee_id=self.eid)
        self.assertEqual(self.db.verify(), [])

    def test_pin(self):
        self.db.set_employee_pin(self.eid, "1234")
        self.assertTrue(self.db.check_employee_pin(self.eid, "1234"))
        self.assertFalse(self.db.check_employee_pin(self.eid, "0000"))

    def test_attempt_tampering_detected(self):
        aid = approve(self.db, self.eid)
        data = self.db.attempt(aid)["data"]
        data["open_scores"] = {i: 2 for i in data["open"]}
        self.db.conn.execute("UPDATE attempts SET data=? WHERE id=?", (json.dumps(data), aid))
        self.db.conn.commit()
        self.assertTrue(any("изменены после утверждения" in p for p in self.db.verify()))

    def test_level_tampering_detected(self):
        self.db.conn.execute("UPDATE employees SET level=4 WHERE id=?", (self.eid,))
        self.db.conn.commit()
        self.assertTrue(any("в обход программы" in p for p in self.db.verify()))

    def test_log_edit_detected(self):
        self.db.log("training", "a", employee_id=self.eid)
        self.db.conn.execute("UPDATE audit_log SET details='b' WHERE event='training'")
        self.db.conn.commit()
        self.assertTrue(any("изменена" in p for p in self.db.verify()))

    def test_log_middle_deletion_detected(self):
        for i in range(3):
            self.db.log("training", str(i), employee_id=self.eid)
        self.db.conn.execute("DELETE FROM audit_log WHERE details='1'")
        self.db.conn.commit()
        self.assertTrue(self.db.verify())

    def test_log_tail_deletion_detected(self):
        self.db.log("training", "last", employee_id=self.eid)
        self.db.conn.execute("DELETE FROM audit_log WHERE details='last'")
        self.db.conn.commit()
        self.assertTrue(any("последние записи" in p for p in self.db.verify()))

    def test_done_attempt_cannot_be_deleted(self):
        aid = approve(self.db, self.eid)
        with self.assertRaises(ValueError):
            self.db.delete_attempt(aid)

    def test_attempt_records_bank_version(self):
        aid = self.db.create_attempt(self.eid, "U1-U2", "exam", L.build_attempt("U1-U2"))
        self.assertEqual(self.db.attempt(aid)["data"]["bank_fingerprint"], integrity.bank_fingerprint())


if __name__ == "__main__":
    unittest.main()
