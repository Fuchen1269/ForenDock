"""S15 completion and deterministic registration/publication interleavings, no sleeps."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from forendock import analyzers
from forendock.entities import AnalysisContext
from forendock.protocol import Fault
from forendock.workspace import digest
from tests.s15_cases import FORMATS, GROUPS, NAME, Trial, collect, generate


class CompanionValidity(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.samples = self.root / "samples"
        generate(self.samples)

    def start(self, group="01-wal"):
        t = self.enterContext(closing(Trial(self.root / group, self.samples, group)))
        t.before()
        return t

    def test_all_arrival_orders(self):
        observations = list(collect(self.samples))
        self.assertEqual(len(observations), 30)
        for actual, receipt in observations:
            group, step = actual["group"], actual["step"]
            with self.subTest(group=group, step=step):
                first = step == "before"
                stale = step in {"late", "repeat", "reopen"}
                expected = ["initial"] if first or group == "03-shm" else ["updated"] if group == "01-wal" else []
                self.assertEqual(actual["current_bodies"], expected)
                self.assertEqual(actual["old_answer"], "SUBMITTED" if first else "STALE" if stale else "N/A")
                self.assertEqual(actual["strict_md_old"], "PASS" if first else "BLOCKED" if stale else "N/A")
                self.assertEqual(actual["old_official_output"], first)
                self.assertEqual(actual["control_bodies"], ["independent"])
                self.assertEqual(actual["control_answer"], "SUBMITTED")
                self.assertTrue(actual["original_hashes_unchanged"])
                self.assertEqual(receipt["package"]["reports"], not stale)
                self.assertEqual(len(receipt["official_members"]), 0 if stale else len(FORMATS))
                if stale:
                    self.assertTrue(all("STALE" in reason for reason in receipt["exports"].values()))
                if step == "late":
                    self.assertEqual(receipt["jobs"][-1]["related"], 1)
                if not first:
                    self.assertEqual(isinstance(receipt["schema"], str), group not in {"01-wal", "03-shm"})
                    if group == "01-wal":
                        self.assertIn("messages_v2", receipt["schema"]["items"])
                    if GROUPS[group] == "-journal":
                        self.assertTrue(receipt["warnings"])
                    else:
                        current, = [r for r in receipt["runs"] if r["active"] and len(r["inputs"]) == 2]
                        self.assertEqual({i["role"] for i in current["inputs"]}, {"raw_db", GROUPS[group][1:]})
                        self.assertEqual(current["summary"].get("partial", False), group == "02-wal-cut")

    def check_retired(self, t):
        self.assertEqual([r["body_text"] for r in t.rows()], ["independent"])
        self.assertEqual(t.rows(msg_id="101"), [])
        self.assertEqual(t.rows(text="initial"), [])
        self.assertEqual([r["source_uri"] for r in t.rows("mobile.inventory")], [t.control_uri])
        self.assertEqual([r["source_uri"] for r in t.rows("mobile.diff", status="only_left")
                          if r.get("source_uri") == t.uri_main], [])
        self.assertEqual({q["qid"]: q["state"] for q in t.rows("questions.list")},
                         {"Q1": "STALE", "Q2": "SUBMITTED"})
        old_run = t.old["mobile_snapshot"]["runs"][t.uri_main]
        store = t.service.mobile.store
        self.assertFalse(store.runs(history=True, run_id=old_run)[0]["active"])
        old_obs, = store.observations(run_id=old_run, history=True)
        self.assertEqual(old_obs["body_text"], "initial")
        self.assertFalse(store.field_values(run_id=old_run))
        self.assertEqual(store.observations(obs_id=old_obs["obs_id"]), [])
        self.assertEqual(t.ws.require("answer", t.old["id"]), t.old)
        for fmt in FORMATS:
            with self.assertRaisesRegex(Fault, "Q1.*STALE"):
                t.rpc("report.export", format=fmt)
        self.assertFalse(t.rpc("project.export", id=t.hub.active)["reports"])
        with self.assertRaises(Fault):
            t.rpc("answer.submit", qid="Q1", value=t.old["value"], uri=t.uri_main, command="再次核验")

    def test_barrier_cancel_reopen_then_retry(self):
        t = self.start()
        previous = t.service.engine._parse
        entered, resume = Event(), Event()

        def pause(node, *args, **kw):
            if node["uri"] == t.uri_main:
                entered.set()
                if not resume.wait(10):
                    raise TimeoutError
            return previous(node, *args, **kw)

        with patch.object(t.service.engine, "_parse", pause):
            job = t.rpc("case.import", path=str(t.copy(side=True)))
            try:
                self.assertTrue(entered.wait(10))
                self.check_retired(t)
            finally:
                t.rpc("job.cancel", id=job["id"])
                resume.set()
                t.service.engine.scheduler.submit(lambda: None).result(timeout=10)
        self.assertEqual(t.rpc("job.get", id=job["id"])["state"], "CANCELLED")
        t.close()
        t.open()
        self.check_retired(t)
        retry = t.rpc("job.retry", id=job["id"])
        t.service.engine.scheduler.submit(lambda: None).result(timeout=10)
        self.assertEqual(t.rpc("job.get", id=retry["id"])["state"], "SUCCEEDED")
        self.assertEqual([r["body_text"] for r in t.rows(msg_id="101")], ["updated"])
        self.assertEqual(t.ws.require("question", "Q1")["state"], "STALE")

    def test_failed_job_without_publication_retries_without_reviving_old_answer(self):
        t = self.start("03-shm")
        side = t.copy(side=True)
        with patch.object(t.service.engine, "_parse", side_effect=Fault("controlled failure")):
            job = t.rpc("case.import", path=str(side), wait=True)
        self.assertEqual(job["state"], "FAILED")
        self.check_retired(t)
        t.ingest(side)
        self.assertEqual([r["body_text"] for r in t.rows(msg_id="101")], ["initial"])
        t.submit("Q1", t.uri_main)
        version = t.service.mobile.store.version()
        t.ingest(side)
        self.assertEqual(t.service.mobile.store.version(), version)
        t.rpc("report.export", format="json")

    def test_delayed_real_analyzer_callback_rejected(self):
        t = self.start()
        node = t.ws.node(t.uri_main)
        context = AnalysisContext(t.ws, node, [], lambda: None)
        analyzers.analyze(context)
        callback, = context.on_publish
        t.ingest(t.copy(side=True))
        with self.assertRaises(Fault):
            callback()
        with self.assertRaises(Fault):
            t.service.mobile.store.publish_run(node)
        self.assertEqual([r["body_text"] for r in t.rows(msg_id="101")], ["updated"])

    def test_changed_unregistered_bytes_disable_fast_and_slow_reads(self):
        t = self.start()
        path = Path(t.ws.node(t.uri_main)["path"])
        path.write_bytes(path.read_bytes() + b"changed")
        self.check_retired(t)

    def test_unresolved_group_refuses_resubmission(self):
        for group in ("04-journal-marker", "05-journal-sqlite", "02-wal-cut"):
            with self.subTest(group=group):
                t = self.start(group)
                t.ingest(t.copy(side=True))
                with self.assertRaises(Fault):
                    t.rpc("answer.submit", qid="Q1", value=t.old["value"], uri=t.uri_main, command="试图复用")

    def test_rollback_and_legacy_first_read(self):
        t = self.start("05-journal-sqlite")
        path = t.copy(side=True)
        with self.assertRaises(InterruptedError), t.ws.transaction():
            t.ws.register(path)
            self.check_retired(t)
            raise InterruptedError
        self.assertEqual(t.ws.require("question", "Q1")["state"], "SUBMITTED")
        # Only for migration: reproduce the pre-fix registered node in an otherwise genuine
        # pre-existing case. Keep observations, indexes and signed answers untouched.
        t.close()
        from forendock.workspace import CaseWorkspace
        with closing(CaseWorkspace(t.ws.root)) as legacy:
            legacy.register(path)
        for _ in range(2):
            t.open()
            self.check_retired(t)
            t.close()
        t.open()

    def test_same_folder_other_name_and_same_path_aba(self):
        t = self.start()
        main = t.root / "target" / NAME
        other = main.with_name("elsewhere.db-shm")
        other.write_bytes(b"companion for another database")
        self.assertEqual(t.ingest(other)["related"], 0)
        t.rpc("report.export", format="md")
        one = main.read_bytes()
        for i in (3, 4):
            t.submit(f"Q{i}", t.uri_main)
        main.write_bytes((self.samples / "control" / NAME).read_bytes())
        t.ingest(t.root / "target")
        main.write_bytes(one)
        t.ingest(t.root / "target")
        self.assertEqual(t.uri(main), t.uri_main)
        self.assertEqual(digest(main), t.old["sha256"])
        self.assertEqual({q["qid"]: q["state"] for q in t.rows("questions.list")},
                         {"Q1": "STALE", "Q2": "SUBMITTED", "Q3": "STALE", "Q4": "STALE"})
        self.assertEqual([r["body_text"] for r in t.rows(msg_id="101")], ["initial"])

    def test_retired_audit_and_issue_coordinates(self):
        t = self.start("05-journal-sqlite")
        t.ingest(t.copy(side=True))
        problems = t.rows("mobile.inventory", scope="issues")
        self.assertEqual([r["source_uri"] for r in problems], [t.uri_main])
        self.assertIn("回滚日志", problems[0]["reason"])
        self.assertEqual({v["sha256"] for v in problems[0]["inputs"]},
                         {v[0] for p, v in t.copies.items() if p.is_relative_to(t.root / "target")})
        prior, = [r for r in t.rows("mobile.inventory", scope="runs") if r["status"] == "STALE"]
        row, = t.rows("mobile.history", run_id=prior["run_id"])
        self.assertEqual((row["run_status"], row["body_text"]), ("STALE", "initial"))
        self.assertFalse(t.rows("mobile.history", uri=t.uri_main))
        self.assertFalse(t.rows("mobile.messages", include_history=True, msg_id="101"))
        with self.assertRaises(Fault):
            t.rows("mobile.history", run_id=prior["run_id"], uri=t.control_uri)

    def test_export_rechecks_after_render_and_preserves_previous_report(self):
        for packaged in (False, True):
            t = self.start("01-wal" if packaged else "03-shm")
            t.rpc("report.export", format="md")
            path = t.ws.root / "writeup.md"
            before = digest(path)
            render = t.service.reports.render
            def change(pairs, fmt):
                data = render(pairs, fmt)
                if fmt == "md":
                    (t.root / "target" / NAME).write_bytes(b"changed after initial check")
                return data
            with patch.object(t.service.reports, "render", change), self.assertRaises(Fault):
                if packaged:
                    t.rpc("project.export", id=t.hub.active)
                else:
                    t.rpc("report.export", format="md")
            self.assertEqual(digest(path), before)
            self.assertFalse(list((t.hub.root / "exports").glob("*.zip")))

    def test_derived_sibling_with_separate_physical_directory(self):
        t = self.start("05-journal-sqlite")
        child = t.ws.derive(t.uri_main, "child.db", lambda f: f.write((t.root / "target" / NAME).read_bytes()),
                            "sqlite", namespace="1"*32, relative="d/child.db")
        list(t.service.engine._parse_members([child], lambda: None))
        self.assertTrue(t.service.mobile.store.runs(source_uri=child["uri"]))
        t.ws.derive(t.uri_main, "child.db-journal", lambda f: f.write(b"other"), "unknown",
                    namespace="2"*32, relative="elsewhere/child.db-journal")
        self.assertTrue(t.service.mobile.store.runs(source_uri=child["uri"]))
        journal = t.ws.derive(t.uri_main, "child.db-journal", lambda f: f.write(b"journal"), "unknown",
                              namespace="3"*32, relative="d/child.db-journal")
        self.assertFalse(t.service.mobile.store.runs(source_uri=child["uri"]))
        self.assertTrue(any(warning for _, warning in t.service.engine._parse_members([child, journal], lambda: None)))
        self.assertFalse(t.service.mobile.store.runs(source_uri=child["uri"]))
        self.assertTrue(t.service.mobile.store.runs(source_uri=t.uri_main))

    def test_unchanged_bytes_late_callback_after_template_selection(self):
        t = self.start()
        ctx = AnalysisContext(t.ws, t.ws.node(t.uri_main), [], lambda: None)
        analyzers.analyze(ctx)
        rule = dict(name="changed", version=1, table_pattern="messages_v2", columns=dict(body_text="body"))
        version = t.service.mobile.store.version()
        saved = t.rpc("mobile.template", action="save", rule=rule, expected_version=version)
        run = t.rpc("mobile.template", action="apply", name="changed", uri=t.uri_main, expected_version=saved["version"])
        with self.assertRaisesRegex(Fault, "代次"):
            ctx.on_publish[0]()
        self.assertEqual(t.service.mobile.store.runs(source_uri=t.uri_main)[0]["run_id"], run["run_id"])
