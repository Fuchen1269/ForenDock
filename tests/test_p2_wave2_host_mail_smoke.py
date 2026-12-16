"""Dispatch 09. Synthetic host traces, MIME byte ranges and independently built NDB pages."""
import gzip
import hashlib
import io
import ipaddress
import json
import plistlib
import sqlite3
import struct
import zipfile
import zlib
from contextlib import closing
from email.message import EmailMessage
from email.policy import SMTP
from unittest.mock import patch

from forendock.entities import AnalysisContext
from forendock.native import desktop_mail, macos_linux
from forendock.protocol import Fault
from forendock.timeline import instant
from tests.test_host_server_p0 import CaseTests


def fs_page(version, path, event, flags):
    record = path.encode()+b"\0"+struct.pack("<QI", event, flags)
    if version >= 2:
        record += struct.pack("<Q", 1000+event)
    if version == 3:
        record += b"\x01\x02\x03\x04"
    return struct.pack("<4sII", f"{version}SLD".encode(), 0, 12+len(record))+record


def utmp(kind, user, address):
    row = bytearray(384)
    struct.pack_into("<h2xi32s4s32s256s", row, 0, kind, 123, b"pts/7", b"p007", user.encode(), b"host.invalid")
    struct.pack_into("<ii16s", row, 340, 1704067200, 123456, ipaddress.ip_address(address).packed)
    return bytes(row)


class HostTests(CaseTests):
    def test_existing_office_and_embedded_signature_paths(self):
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as doc:
            doc.writestr(zipfile.ZipInfo("docProps/core.xml"),
                         "<properties><title>离线文档</title></properties>".encode())
        self.write("sample.docx", package.getvalue())
        self.write("unknown.bin", b"X"*32+b"%PDF-1.7\n")
        self.ingest()
        office, = self.values("office")
        self.assertEqual(office["properties"]["title"], "离线文档")
        hit, = self.facts("embedded_signature")
        self.assertEqual((hit["data"]["kind"], hit["offset"]), ("pdf", 32))

    def test_split_gzip_members_high_ids_and_truncated_input(self):
        first = fs_page(3, "跨段", 2**60+1, 1)
        second = fs_page(2, "下一条", 12, 8)
        cut = gzip.compress(first[:16], mtime=0)
        self.write("unnamed", cut+gzip.compress(first[16:]+second, mtime=0))
        self.write("other", gzip.compress(b"unrelated", mtime=0))
        with patch.object(macos_linux, "MAX_STREAM", len(first)+12):
            self.ingest()
        summary, = self.values("macos_fsevents_summary")
        self.assertEqual((summary["gzip_members"], summary["records"], summary["partial"]), (2, 1, True))
        fact, = self.facts("macos_fsevent")
        row = fact["data"]
        self.assertEqual((fact["offset"], row["stream_offset"], row["path"]), (0, 12, "跨段"))
        self.assertEqual((row["event_id_decimal"], row["node_id_decimal"]), (str(2**60+1), str(2**60+1001)))

    def test_fsevents_pages_gzip_no_duplicates_or_invented_clocks(self):
        first = fs_page(1, "目录/a", 1, 0x00800001)
        second = fs_page(2, "目录/b", 2, 0x01000008)
        self.write(".fseventsd/0001", gzip.compress(first+second, mtime=0))
        self.write(".fseventsd/fseventsd-uuid", first)
        third = fs_page(3, "目录/c", 3, 0x00400010)
        self.write("renamed", third+fs_page(3, "卷", 4, 0x02000346)+fs_page(3, "卷", 5, 0x04000000))
        self.write("truncated", first[:-1])
        self.ingest()
        summaries = self.values("macos_fsevents_summary")
        self.assertCountEqual([(s["records"], s["compressed"], s["partial"]) for s in summaries],
                              [(2, True, False), (3, False, False), (0, False, True)])
        rows = sorted(self.values("macos_fsevent"), key=lambda r: r["event_id"])
        self.assertEqual([r["event_id"] for r in rows], [1, 2, 3, 4, 5])
        self.assertTrue(all(r["timestamps_present"] is False and "epoch" not in r for r in rows+summaries))
        self.assertEqual(rows[0]["path"], "目录/a")
        self.assertEqual((rows[1]["stream_offset"], rows[1]["node_id"]), (len(first)+12, 1002))
        self.assertEqual((rows[2]["node_id"], rows[3]["stream_offset"]), (1003, len(third)+12))
        self.assertEqual([set(r["flag_names"]) for r in rows], [
            {"Created", "IsFile"}, {"Renamed", "IsDir"}, {"Modified", "IsSymlink"},
            {"Removed", "InodeMetaMod", "FinderInfoMod", "ChangeOwner", "XAttrMod", "Mount"}, {"Unmount"}])

    def test_cocoa_instants_metadata_and_quarantine(self):
        self.db("KnowledgeC.db", """
            CREATE TABLE ZOBJECT(Z_PK, ZSTREAMNAME, ZSTARTDATE, ZENDDATE, ZCREATIONDATE, ZVALUESTRING,
                                 ZSOURCE, ZSTRUCTUREDMETADATA);
            INSERT INTO ZOBJECT VALUES(9, '/app/usage', 725760000.125, 725760010, 725760012, '文稿', 4, 7);
            INSERT INTO ZOBJECT VALUES(10, '/device/isLocked', 0, NULL, NULL, '1', NULL, NULL);
            CREATE TABLE ZSOURCE(Z_PK, ZBUNDLEID, ZDEVICEID);
            INSERT INTO ZSOURCE VALUES(4, 'org.example.editor', 'test-device');
            CREATE TABLE ZSTRUCTUREDMETADATA(Z_PK, Z_DKAPPLICATIONACTIVITYMETADATAKEY__BUNDLEID);
            INSERT INTO ZSTRUCTUREDMETADATA VALUES(7, 'org.example.editor');
        """)
        self.db("com.apple.LaunchServices.QuarantineEventsV2", """
            CREATE TABLE LSQuarantineEvent(LSQuarantineEventIdentifier, LSQuarantineTimeStamp,
              LSQuarantineAgentBundleIdentifier, LSQuarantineAgentName, LSQuarantineDataURLString,
              LSQuarantineOriginURLString, LSQuarantineSenderName);
            INSERT INTO LSQuarantineEvent VALUES('L1', 725760000.25, 'org.example.mail', '邮件',
              'file:///demo', 'https://example.invalid/demo', '甲');
        """)
        self.ingest()
        app, lock = self.values("macos_knowledgec")
        self.assertEqual((app["stream_name"], app["value_string"], app["epoch"]),
                         ("/app/usage", "文稿", "1704067200.125"))
        self.assertEqual((app["start_utc"], app["end_utc"], app["created_utc"]),
                         ("2024-01-01T00:00:00.125Z", "2024-01-01T00:00:10Z", "2024-01-01T00:00:12Z"))
        self.assertEqual((app["bundle_id"], app["device_id"]), ("org.example.editor", "test-device"))
        self.assertEqual(app["structured_metadata"]["Z_DKAPPLICATIONACTIVITYMETADATAKEY__BUNDLEID"],
                         "org.example.editor")
        self.assertEqual(lock["start_utc"], "2001-01-01T00:00:00Z")
        item, = self.values("macos_quarantine")
        self.assertEqual((item["event_identifier"], item["timestamp_utc"], item["epoch"]),
                         ("L1", "2024-01-01T00:00:00.25Z", "1704067200.25"))
        self.assertEqual((item["agent_bundle_identifier"], item["agent_name"], item["sender_name"]),
                         ("org.example.mail", "邮件", "甲"))
        self.assertEqual((item["data_url"], item["origin_url"]), ("file:///demo", "https://example.invalid/demo"))
        self.assertEqual(item["row"]["LSQuarantineSenderName"], "甲")

    def test_wal_snapshot_ambiguous_source_and_database_cap(self):
        writer = self.source.parent/"writer.sqlite"
        with closing(sqlite3.connect(writer)) as db:
            db.executescript("""
                CREATE TABLE ZOBJECT(ZSTREAMNAME, ZSTARTDATE, ZENDDATE, ZVALUESTRING, ZSOURCE);
                CREATE TABLE ZSOURCE(Z_PK, ZBUNDLEID);
                INSERT INTO ZSOURCE VALUES(3, 'one'), (3, 'two');
                PRAGMA journal_mode=WAL;
                PRAGMA wal_autocheckpoint=0;
                INSERT INTO ZOBJECT VALUES('/app/inFocus','-0.000000001',0,'文本',3),
                                          ('/media/nowPlaying',2,3,'下一条',NULL);
            """)
            self.write("KnowledgeC.db", writer.read_bytes())
            self.write("KnowledgeC.db-wal", writer.with_suffix(".sqlite-wal").read_bytes())
        with patch.object(macos_linux, "MAX_DATABASE", 1):
            self.ingest()
        event, = self.values("macos_knowledgec")
        self.assertEqual(event["start_utc"], "2000-12-31T23:59:59.999999999Z")
        self.assertEqual(event["epoch"], "978307199.999999999")
        self.assertTrue(event["wal_snapshot"]["commit_index"])
        self.assertNotIn("bundle_id", event)
        partial, = self.values("macos_database_partial")
        self.assertEqual(partial["issues"][0]["next_line"], 2)
        self.assertTrue(partial["partial"])

    def test_launchd_and_freedesktop_xml_ini(self):
        job = dict(Label="org.example.job", Program="/opt/demo", ProgramArguments=["demo", "--中文"],
                   RunAtLoad=True, KeepAlive={"SuccessfulExit": False}, StartInterval=60,
                   WorkingDirectory="/work", UserName="student")
        self.write("LaunchDaemons/demo.plist", plistlib.dumps(job, fmt=plistlib.FMT_BINARY))
        self.write("ordinary.plist", plistlib.dumps(dict(Label="org.example.standard", Program="/opt/demo")))
        xml = ('<plist version="1.0"><dict><key>Label</key><string>org.example.x</string>'
               '<key>Program</key><string>/opt/demo</string></dict></plist>')
        self.write("renamed.plist", xml)
        self.write("recently-used.xbel", """<xbel
                xmlns:bookmark="http://www.freedesktop.org/standards/desktop-bookmarks"
                xmlns:mime="http://www.freedesktop.org/standards/shared-mime-info">
            <bookmark href="file:///one" added="2024-01-01T08:00:00+08:00" modified="2024-01-01T00:01:00Z"
                      visited="2024-01-01T00:02:00Z"><info><metadata owner="http://freedesktop.org">
            <mime:mime-type type="text/plain"/><bookmark:applications>
              <bookmark:application name="Editor" exec="edit %u" count="12"/>
            </bookmark:applications></metadata></info></bookmark></xbel>""")
        self.write("Trash/info/demo.trashinfo", "[Trash Info]\nPath=/home/%E7%94%B2/A%20B+1\n"
                   "DeletionDate=2024-01-01T08:00:00\n")
        self.write("autostart/demo.desktop", "[Desktop Entry]\nName=演示\nExec=run %f\nPath=/demo\nHidden=false\n"
                   "X-GNOME-Autostart-enabled=true\nX-Deepin-Vendor=UOS\nX-UKUI-Phase=1\n[Other]\nName=错节\n")
        self.ingest()
        entries = {r["label"]: r for r in self.values("macos_launchd")}
        self.assertEqual(set(entries), {"org.example.job", "org.example.x", "org.example.standard"})
        entry = entries["org.example.job"]
        self.assertEqual([entry[k] for k in ("program", "program_arguments", "run_at_load", "keep_alive",
                                             "start_interval", "working_directory", "user_name")],
                         ["/opt/demo", ["demo", "--中文"], True, {"SuccessfulExit": False}, 60, "/work", "student"])
        recent, = self.values("linux_recent_file")
        self.assertEqual((recent["href"], recent["mime_type"]), ("file:///one", "text/plain"))
        self.assertEqual((recent["added_utc"], recent["modified_utc"], recent["visited_utc"]),
                         ("2024-01-01T00:00:00Z", "2024-01-01T00:01:00Z", "2024-01-01T00:02:00Z"))
        app, = recent["applications"]
        self.assertEqual((app["name"], app["exec"], app["count"]), ("Editor", "edit %u", 12))
        trash, = self.values("linux_trash_entry")
        self.assertEqual((trash["path"], trash["local_time_raw"]), ("/home/甲/A B+1", "2024-01-01T08:00:00"))
        self.assertFalse(trash["timezone_explicit"])
        self.assertNotIn("epoch", trash)
        desktop, = self.values("linux_desktop_entry")
        self.assertEqual((desktop["name"], desktop["exec"], desktop["path"], desktop["hidden"]),
                         ("演示", "run %f", "/demo", False))
        self.assertEqual([desktop["properties"][k] for k in
                          ("X-GNOME-Autostart-enabled", "X-Deepin-Vendor", "X-UKUI-Phase")], ["true", "UOS", "1"])

    def test_reject_dtd_in_xbel_and_utf16_plist(self):
        self.write("recently-used.xbel", '<!DOCTYPE xbel [<!ENTITY x "test">]><xbel><bookmark href="&x;"/></xbel>')
        xml = ('<!DOCTYPE plist [<!ENTITY x "test">]><plist><dict><key>Label</key><string>&x;</string>'
               '<key>Program</key><string>/opt/demo</string></dict></plist>')
        self.write("LaunchAgents/bad.plist", xml.encode("utf-16"))
        # The independent mobile plist operator can also report a parser warning.
        result = self.service.engine.submit(self.source, wait=True)
        self.assertEqual(result["data"]["state"], "SUCCEEDED")
        self.assertFalse(self.pages("analysis.search", kind="macos_launchd"))
        self.assertFalse(self.pages("analysis.search", kind="linux_recent_file"))
        reviews = self.pages("analysis.search", track="computer", kind="review", filter="DTD")
        self.assertCountEqual([r["name"] for r in reviews], ["bad.plist", "recently-used.xbel"])

    def test_linux_login_offsets_and_syslog_clocks(self):
        self.write("wtmp.1", utmp(7, "demo", "192.0.2.10")+utmp(8, "", "2001:db8::1"))
        self.write("btmp", utmp(6, "bad", "192.0.2.11"))
        self.write("utmp", utmp(99, "skip", "127.0.0.1"))
        self.write("var/log/auth.log.1",
                   "noise\n2024-01-01T08:00:00.123456789+08:00 lab sshd[33]: "
                   "Accepted publickey for demo from 2001:db8::1 port 1200 ssh2\n"
                   "Jan  1 08:01:00 lab sshd[33]: Failed password for invalid user bad from 192.0.2.11 port 1201 ssh2\n"
                   "Jan  1 08:01:01 lab sshd[33]: Invalid user bad from 192.0.2.11 port 1201\n"
                   "Jan  1 08:01:02 lab sshd[33]: pam_unix(sshd:session): session opened for user demo by (uid=0)\n"
                   "Jan  1 08:01:03 lab sshd[33]: pam_unix(sshd:session): session closed for user demo\n")
        self.write("secure", "Jan  1 08:02:00 lab sudo: demo : TTY=pts/7 ; PWD=/work ; USER=root ; COMMAND=/bin/date\n"
                   "Jan  1 08:02:01 lab sshd[44]: Accepted password for demo from 192.0.2.10 port 1202 ssh2\n")
        self.ingest()
        self.assertCountEqual([r["records"] for r in self.values("linux_login_summary")], [2, 1])
        logins = {r["data"]["ut_type"]: r for r in self.facts("linux_login_record")}
        login = logins[7]["data"]
        self.assertEqual((login["type_name"], login["ut_pid"], login["ut_user"], login["ut_line"], login["ut_id"],
                          login["ut_host"]), ("USER_PROCESS", 123, "demo", "pts/7", "p007", "host.invalid"))
        self.assertEqual((login["ut_addr_v6"], logins[8]["data"]["ut_addr_v6"]), ("192.0.2.10", "2001:db8::1"))
        self.assertEqual((logins[8]["offset"], login["timestamp_utc"], login["epoch"]),
                         (384, "2024-01-01T00:00:00.123456Z", "1704067200.123456"))
        self.assertTrue(logins[6]["data"]["failed_attempt"])
        self.assertFalse(login["failed_attempt"])
        events = self.values("linux_auth_event")
        self.assertCountEqual([r["event"] for r in events], ["accepted", "accepted", "failed", "invalid_user",
                                                            "session_opened", "session_closed", "sudo"])
        hit, = [r for r in events if r.get("method") == "publickey"]
        self.assertEqual((hit["line"], hit["user"], hit["source_ip"], hit["port"]), (2, "demo", "2001:db8::1", 1200))
        self.assertEqual((hit["timestamp_utc"], hit["epoch"]),
                         ("2024-01-01T00:00:00.123456789Z", "1704067200.123456789"))
        failed, = [r for r in events if r["event"] == "failed"]
        self.assertEqual((failed["user"], failed["method"], failed["local_time_raw"]),
                         ("bad", "password", "Jan  1 08:01:00"))
        self.assertFalse(failed["timezone_explicit"])
        self.assertNotIn("timestamp_utc", failed)
        self.assertNotIn("epoch", failed)
        self.assertEqual([r["command"] for r in events if r["event"] == "sudo"], ["/bin/date"])

    def test_host_record_limits_and_explicit_trash_zone(self):
        self.write("btmp.1", utmp(6, "user", "192.0.2.1")*3)
        self.write("bad/wtmp", utmp(7, "demo", "192.0.2.1")+b"x")
        self.write("events", fs_page(1, "一", 1, 1)+fs_page(2, "二", 2, 2)+fs_page(3, "三", 3, 8))
        event = "Jan  1 08:00:00 h sshd[2]: Invalid user demo from 192.0.2.1 port 33\n"
        self.write("secure.1", "ignored\n"*9999+event*2)
        self.write("item.trashinfo", "[Trash Info]\nPath=old\nDeletionDate=2024-01-01T05:30:00+05:30\n")
        with patch.object(macos_linux, "MAX_RECORDS", 2):
            self.ingest()
        logins, = self.values("linux_login_summary")
        self.assertEqual((logins["records"], logins["next_offset"], logins["partial"]), (2, 768, True))
        changes, = self.values("macos_fsevents_summary")
        self.assertEqual((changes["records"], changes["partial"]), (2, True))
        auth, = self.facts("linux_auth_event")
        self.assertEqual((auth["line"], auth["offset"]), (10000, len(b"ignored\n")*9999))
        trash, = self.values("linux_trash_entry")
        self.assertEqual((trash["timezone_explicit"], trash["epoch"]), (True, "1704067200"))

    def test_invalid_utf8_and_repeated_configuration_keys_are_recoverable(self):
        entry = b"[Desktop Entry]\r\nName=\xff\r\nExec=demo one\r\nExec=demo two\r\nX-UKUI-Test=preserved\r\n"
        auth = b"Jan  1 00:00:00 lab sshd[1]: Invalid user \xfe from 192.0.2.2 port 23"
        self.write("Desktop/demo.desktop", entry)
        self.write("auth.log", auth+b"\r\n")
        self.ingest()
        desktop, = self.values("linux_desktop_entry")
        self.assertTrue(desktop["duplicate_keys"] and desktop["invalid_utf8"])
        self.assertEqual(bytes.fromhex(desktop["raw_hex"]), entry)
        self.assertEqual([r["value"] for r in desktop["occurrences"] if r["key"] == "Exec"],
                         ["demo one", "demo two"])
        event, = self.values("linux_auth_event")
        self.assertEqual(bytes.fromhex(event["text_hex"]), auth)


CONTENT = b"\x00\xff\r\n\x80payload\x00"
ENVELOPE = b"From student@example.invalid Mon Jan  1 00:00:00 2024\r\n"


def mime_sample(text):
    mail = EmailMessage(policy=SMTP)
    mail["Received"] = ("from first.invalid (first.invalid [192.0.2.3]) by receiver.invalid "
                        "with ESMTPS; Mon, 01 Jan 2024 08:02:00 +0800")
    mail["Received"] = ("from second.invalid ([IPv6:2001:db8::1]) by first.invalid "
                        "with SMTP; Mon, 01 Jan 2024 00:01:00 -0000")
    mail["From"] = "发件人 <sender@example.invalid>"
    mail["To"] = "student@example.invalid"
    mail["Cc"] = "copy@example.invalid"
    mail["Bcc"] = "blind@example.invalid"
    mail["Reply-To"] = "reply@example.invalid"
    mail["Message-ID"] = "<demo@lab.invalid>"
    mail["In-Reply-To"] = "<prior@lab.invalid>"
    mail["References"] = "<root@lab.invalid> <prior@lab.invalid>"
    mail["Date"] = "Mon, 01 Jan 2024 08:00:00 +0800"
    mail["Subject"] = "核验邮件"
    mail.set_content(text)
    mail.add_alternative("<html><body><p>静态 &amp; 可读</p></body></html>", subtype="html")
    mail.set_boundary("fdock-alternative")
    mail.add_attachment(CONTENT, maintype="application", subtype="octet-stream", filename="../../证据.bin")
    mail.set_boundary("fdock-mixed")
    return mail.as_bytes()


class MailTests(CaseTests):
    def test_failed_post_read_verification_publishes_neither_facts_nor_files(self):
        self.write("unverified.eml", mime_sample("测试"))
        ws = self.service.ws
        node = ws.register(self.source/"unverified.eml")
        ctx = AnalysisContext(ws, node, [], lambda: None)
        ctx.head = ctx.read(65536)
        parse = desktop_mail._message

        def mismatch(*args, **kwargs):
            row, files = parse(*args, **kwargs)
            self.assertEqual(len(files), 1)
            # Challenge the final comparison in memory. The source and manifest stay intact.
            node["sha256"] = "0"*64
            return row, files

        with patch.object(desktop_mail, "_message", mismatch), self.assertRaisesRegex(Fault, "SHA-256"):
            desktop_mail.analyze(ctx)
        self.assertEqual(ctx.facts, [])
        self.assertEqual(ws.outputs(node["uri"]), [])
        self.assertFalse(list(ws.derived.rglob("*.provenance.json")))

    def test_malformed_multipart_and_quoted_auth_do_not_create_false_evidence(self):
        self.write("secure.eml", "Subject: quoted\n\nJan  1 08:00:00 lab sshd[44]: "
                   "Accepted password for demo from 192.0.2.10 port 1202 ssh2\n")
        self.write("broken.eml", "Subject: malformed\nMIME-Version: 1.0\n"
                   "Content-Type: multipart/mixed; boundary=missing\n\nunframed text")
        self.ingest()
        self.assertFalse(self.facts("linux_auth_event"))
        messages = {row["subject"]: row for row in self.values("email_message")}
        self.assertIn("sshd[44]", messages["quoted"]["text_preview"])
        self.assertTrue(messages["malformed"]["partial"])
        self.assertFalse(messages["malformed"]["attachments"])
        self.assertFalse(self.service.ws.nodes(area="derived")["data"]["items"])

    def test_attached_rfc822_bytes_static_html_and_unknown_charset(self):
        child = b"Subject: nested\r\n\t  original folding\r\nX-Demo: alpha\r\n\r\nchild text\r\n"
        self.write("attached.eml", (
            b"Subject: outer\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=unit\r\n\r\n"
            b"--unit\r\nContent-Type: text/html; charset=unknown-charset\r\n\r\n"
            b"<head><style>hidden</style></head><p>first</p><script>hidden</script><p>last</p>\r\n"
            b"--unit\r\nContent-Type: message/rfc822\r\n"
            b"Content-Disposition: attachment; filename=inner.eml\r\n\r\n"+child+b"\r\n--unit--\r\n"))
        self.ingest()
        row, = self.values("email_message")
        self.assertEqual((row["subject"], row["html_preview"]), ("outer", "first\nlast"))
        self.assertNotIn("child text", row["text_preview"])
        self.assertIn("InvalidCharset", row["defects"])
        item, = row["attachments"]
        self.assertEqual((item["sha256"], item["size"]), (hashlib.sha256(child).hexdigest(), len(child)))
        self.assertEqual(self.service.ws.resolve(item["derived_uri"]).read_bytes(), child)

    def test_repeated_dates_rejected_and_truncated_attachment_never_derived(self):
        self.write("conflict.eml", "Date: 1 Jan 2024 00:00:00 +0000\nDate: 2 Jan 2024 00:00:00 +0000\n"
                   "Subject: duplicate\n\nbody")
        self.write("limit.eml", b"Subject: too long\r\nContent-Type: application/octet-stream\r\n"
                   b"Content-Disposition: attachment; filename=big.bin\r\n\r\n"+b"x"*400)
        with patch.object(desktop_mail, "EML_MAX_BYTES", 200):
            self.ingest()
        rows = {r["subject"]: r for r in self.values("email_message")}
        self.assertEqual(set(rows), {"duplicate", "too long"})
        self.assertNotIn("epoch", rows["duplicate"])
        self.assertEqual(len(rows["duplicate"]["repeated_headers"]["date"]), 2)
        self.assertTrue(all(r["partial"] for r in rows.values()))
        self.assertNotIn("attachments", rows["too long"])
        self.assertFalse(self.service.ws.nodes(area="derived")["data"]["items"])

    def test_sniffed_mime_routes_bounded_detail_and_derivation(self):
        text = "教材内容"*800
        raw = mime_sample(text)
        self.write("renamed", raw)
        self.ingest()
        hit, = self.pages("analysis.search", track="computer", kind="email_message")
        self.assertTrue(hit["data"]["detail_paged"])
        row = self.detail(hit["id"])["data"]
        self.assertEqual(self.values("email_message"), [row])
        self.assertEqual((row["subject"], row["message_id"], row["in_reply_to"], row["references"]),
                         ("核验邮件", "<demo@lab.invalid>", "<prior@lab.invalid>",
                          "<root@lab.invalid> <prior@lab.invalid>"))
        self.assertIn("发件人", row["from"])
        self.assertEqual((row["to"], row["cc"], row["bcc"], row["reply_to"]),
                         ("student@example.invalid", "copy@example.invalid", "blind@example.invalid",
                          "reply@example.invalid"))
        self.assertEqual((row["timezone_explicit"], row["timestamp_utc"], row["epoch"]),
                         (True, "2024-01-01T00:00:00Z", "1704067200"))
        first, second = row["received"]
        self.assertEqual((first["from_host"], first["by_host"], first["with_proto"], first["ip"], first["epoch"]),
                         ("first.invalid", "receiver.invalid", "ESMTPS", "192.0.2.3", "1704067320"))
        self.assertEqual((second["from_host"], second["ip"]), ("second.invalid", "2001:db8::1"))
        self.assertFalse(second["timezone_explicit"])
        self.assertNotIn("epoch", second)
        self.assertTrue(text.startswith(row["text_preview"]))
        self.assertTrue(0 < len(row["text_preview"]) <= 2048)
        self.assertGreaterEqual(row["text_length"], len(text))
        self.assertIn("静态 & 可读", row["html_preview"])
        self.assertNotIn("<p>", row["html_preview"])
        self.assertGreaterEqual(row["html_length"], len(row["html_preview"]))
        attachment, = row["attachments"]
        sha = hashlib.sha256(CONTENT).hexdigest()
        self.assertEqual((attachment["filename"], attachment["content_type"], attachment["size"], attachment["sha256"]),
                         ("../../证据.bin", "application/octet-stream", len(CONTENT), sha))
        ws = self.service.ws
        path = ws.resolve(attachment["derived_uri"])
        self.assertTrue(path.is_relative_to(ws.derived))
        self.assertNotIn("..", path.name)
        self.assertEqual(path.read_bytes(), CONTENT)
        proof = json.loads(path.with_name(path.name+".provenance.json").read_bytes())
        self.assertEqual((proof["source"], proof["source_sha256"], proof["sha256"]),
                         (hit["uri"], hashlib.sha256(raw).hexdigest(), sha))

    def test_only_eligible_attachments_consume_slots_and_duplicate_names_stay_distinct(self):
        message = EmailMessage(policy=SMTP)
        message["Subject"] = "same names"
        message.set_content("body")
        payloads = (b"", b"oversize", b"abc", b"d", b"e")
        for payload in payloads:
            message.add_attachment(payload, maintype="application", subtype="octet-stream", filename="item.bin")
        message.set_boundary("fdock-same")
        self.write("items.eml", message.as_bytes())
        with patch.object(desktop_mail, "MAX_ATTACHMENTS", 2), patch.object(desktop_mail, "MAX_ATTACHMENT_BYTES", 3):
            self.ingest()
        row, = self.values("email_message")
        items = row["attachments"]
        self.assertEqual([i["sha256"] for i in items], [hashlib.sha256(p).hexdigest() for p in payloads])
        files = [self.service.ws.resolve(i["derived_uri"]) for i in items if "derived_uri" in i]
        self.assertEqual([p.read_bytes() for p in files], [b"abc", b"d"])
        self.assertNotEqual(*files)

    def test_mbox_byte_ranges_local_dates_and_no_bulk_derivation(self):
        date = "Mon, 01 Jan 2024 08:00:00"
        first = (f"From: demo@lab.invalid\r\nDate: {date} -0000\r\nSubject: x\r\n\r\n"
                 "前文\r\n>From quoted\r\nFrom not an envelope\r\nplain body\r\n").encode()
        second = mime_sample("短正文")
        raw = ENVELOPE+first+ENVELOPE+second
        self.write("Inbox", raw)
        self.write("naive.eml", f"Date: {date}\nSubject: local\n\nbody")
        self.ingest()
        summary, = self.values("mbox_summary")
        self.assertEqual((summary["messages"], summary["partial"]), (2, False))
        self.assertIsNone(summary.get("next_offset"))
        facts = {f["data"]["subject"]: f for f in self.facts("email_message")}
        self.assertEqual(set(facts), {"x", "核验邮件", "local"})
        for title, start, message in (("x", 0, first), ("核验邮件", len(ENVELOPE+first), second)):
            fact = facts[title]
            row = fact["data"]
            self.assertEqual((row["envelope_offset"], row["offset"], fact["offset"], row["byte_length"]),
                             (start, start+len(ENVELOPE), start+len(ENVELOPE), len(message)))
            self.assertEqual(raw[row["offset"]:row["offset"]+row["byte_length"]], message)
        for title, raw_date in (("local", date), ("x", date+" -0000")):
            row = facts[title]["data"]
            self.assertEqual((row["local_time_raw"], row["timezone_explicit"]), (raw_date, False))
            self.assertNotIn("timestamp_utc", row)
            self.assertNotIn("epoch", row)
        attachment, = facts["核验邮件"]["data"]["attachments"]
        self.assertEqual((attachment["sha256"], attachment["size"]),
                         (hashlib.sha256(CONTENT).hexdigest(), len(CONTENT)))
        self.assertNotIn("derived_uri", attachment)
        self.assertFalse(self.service.ws.nodes(area="derived")["data"]["items"])

    def test_mbox_resume_starts_at_first_unfinished_envelope(self):
        unit = ENVELOPE+b"From: lab@example.invalid\r\nSubject: item\r\n\r\nbody\r\n"
        self.write("by-count.mbox", unit*3)
        self.write("by-size.mbox", unit+ENVELOPE+b"From: x@lab.invalid\n\n"+b"x"*500)
        with (patch.object(desktop_mail, "MBOX_MAX_MESSAGES", 2),
              patch.object(desktop_mail, "MBOX_MAX_BYTES", len(unit)*3)):
            self.ingest()
        self.assertCountEqual([(r["messages"], r["partial"], r["next_offset"]) for r in self.values("mbox_summary")],
                              [(2, True, 2*len(unit)), (1, True, len(unit))])
        self.assertEqual(len(self.facts("email_message")), 3)

    def test_mbox_chunk_boundary_and_non_envelope_text(self):
        head = ENVELOPE+b"Subject: long line\n\n"
        first = head+b"a"*(65536-3-len(head)-1)+b"\n"
        last = b"Return-Path: <x@example.invalid>\nSubject: second\n\nlast"
        self.write("plain", b"From my point of view\nno header\n")
        self.write("archive", first+ENVELOPE+last)
        self.ingest()
        summary, = self.values("mbox_summary")
        self.assertEqual((summary["messages"], summary["partial"]), (2, False))
        one, two = self.values("email_message")
        self.assertEqual(one["byte_length"], len(first)-len(ENVELOPE))
        self.assertEqual((two["envelope_offset"], two["byte_length"], two["text_preview"]),
                         (65533, len(last), "last"))


def property_context(wide=True):
    """Single HN with a BTH header, six sorted PC entries, then their HID allocations."""
    text_type, codec = (0x1f, "utf-16le") if wide else (0x1e, "ascii")
    fields = [(0x0037, "主题" if wide else "Title"), (0x0039, 133485408001234567),
              (0x0c1a, "Sender"), (0x0c1f, "s@example.invalid"), (0x0e04, "Reader"),
              (0x0e06, 133485408019876543)]
    leaves = b"".join(struct.pack("<HHI", prop, text_type if isinstance(value, str) else 0x40, index << 5)
                      for index, (prop, value) in enumerate(fields, 3))
    allocations = [struct.pack("<BBBBI", 0xb5, 2, 6, 0, 0x40), leaves]
    allocations.extend(value.encode(codec) if isinstance(value, str) else struct.pack("<Q", value)
                       for _, value in fields)
    raw = bytearray(12)
    starts = [12]
    for body in allocations:
        raw.extend(body)
        starts.append(len(raw))
    if len(raw) % 2:
        raw.append(0)
    struct.pack_into("<HBBII", raw, 0, len(raw), 0xec, 0xbc, 0x20, 0)
    raw.extend(struct.pack("<HH"+"H"*len(starts), len(allocations), 0, *starts))
    return bytes(raw)


def pst(version=23, *, crypt=0, error=None, payload=None, bid=0x100, subnode=False):
    """Minimal ANSI or Unicode NDB. The NBT uses an intermediate page to reach its leaf."""
    wide = version >= 21
    ptr = "Q" if wide else "I"
    raw = bytearray(0x5000)

    def crc(data):
        return zlib.crc32(data, 0xffffffff) ^ 0xffffffff

    def seal(offset, key, body, page_type=None):
        size = 16 if wide else 12
        length = 512 if page_type else (len(body)+size+63) & ~63
        raw[offset:offset+len(body)] = body
        stamp = offset ^ key
        struct.pack_into("<HH", raw, offset+length-size, page_type*257 if page_type else len(body),
                         (stamp ^ (stamp >> 16)) & 0xffff)
        if wide:
            struct.pack_into("<IQ", raw, offset+length-12, crc(body), key)
        else:
            struct.pack_into("<II", raw, offset+length-8, key, crc(body))

    def page(offset, key, kind, entries, level=0):
        body = bytearray(496 if wide else 500)
        start = 488 if wide else 496
        stride = len(entries[0])
        body[:stride*len(entries)] = b"".join(entries)
        struct.pack_into("<BBBB", body, start, len(entries), start//stride, stride, level)
        seal(offset, key, body, kind)

    def node(nid, block, parent, sub=0):
        return struct.pack("<"+ptr*3+"I"+("4x" if wide else ""), nid, block, sub, parent)

    def block(key, offset, body):
        seal(offset, key, body)
        return struct.pack("<"+ptr*2+"HH"+("4x" if wide else ""), key, offset, len(body), 2)

    struct.pack_into("<4s4x2sHHBB", raw, 0, b"!BDN", b"SM", version, 19, 1, 1)
    struct.pack_into("<"+ptr, raw, 184 if wide else 168, len(raw))
    struct.pack_into("<"+ptr*4, raw, 216 if wide else 184, 11, 0x5200 if error == "root" else 0x4600, 12, 0x4800)
    struct.pack_into("<BB", raw, 512 if wide else 460, 0x80, crypt)
    struct.pack_into("<I", raw, 4, crc(raw[8:479]))
    if wide:
        struct.pack_into("<I", raw, 524, crc(raw[8:524]))
    child = (11, 0x4600) if error == "cycle" else (13, 0x4a00)
    page(0x4600, 11, 0x81, [struct.pack("<"+ptr*3, 0x8022, *child)], 9 if error == "depth" else 1)
    nodes = [node(0x8022, 0, 0), node(0x200024, bid, 0x8022, 0x106 if subnode else 0)]
    body = property_context(wide) if payload is None else payload
    blocks = [block(bid, 0x4c00, body)]
    if subnode:
        # Subject HNID references a subnode via an SI branch and an SL leaf.
        si = struct.pack("<BBH4xQQ", 2, 1, 1, 0x11f, 0x10a)
        sl = struct.pack("<BBH4xQQQ", 2, 0, 1, 0x11f, 0x10c, 0)
        blocks += [block(0x106, 0x4d00, si), block(0x10a, 0x4d40, sl),
                   block(0x10c, 0x4d80, "独立主题".encode("utf-16le"))]
    if error in ("xblock", "xxblock"):
        nodes.insert(1, node(0x100028, 0x106, 0x8022))
        level = 1 if error == "xblock" else 2
        blocks.append(block(0x106, 0x4e00, struct.pack("<BBHI"+ptr, 1, level, 1, len(body), bid)))
    page(0x4a00, 13, 0x81, nodes)
    page(0x4800, 12, 0x80, blocks)
    return bytes(raw)


def store_4k():
    """Version 36 uses 16-bit page counts, 24-byte trailers and 512-byte block alignment."""
    raw = bytearray(0x5000)
    source = property_context()
    payload = zlib.compress(source)

    def crc(data):
        return zlib.crc32(data, 0xffffffff) ^ 0xffffffff

    def page(offset, key, tag, entry):
        raw[offset:offset+len(entry)] = entry
        struct.pack_into("<HHBB", raw, offset+4056, 1, 4056//len(entry), len(entry), 0)
        struct.pack_into("<BBHIQQ", raw, offset+4072, tag, tag, offset ^ key,
                         crc(raw[offset:offset+4072]), key, 0)

    struct.pack_into("<4s4x2sHHBB", raw, 0, b"!BDN", b"SM", 36, 19, 1, 1)
    struct.pack_into("<Q", raw, 184, len(raw))
    struct.pack_into("<4Q", raw, 216, 11, 0x1000, 12, 0x2000)
    raw[512] = 0x80
    struct.pack_into("<I", raw, 4, crc(raw[8:479]))
    struct.pack_into("<I", raw, 524, crc(raw[8:524]))
    page(0x1000, 11, 0x81, struct.pack("<QQQII", 0x200024, 0x100, 0, 0, 0))
    page(0x2000, 12, 0x80, struct.pack("<QQHHI", 0x100, 0x3200, len(payload), 2, 0))
    raw[0x3200:0x3200+len(payload)] = payload
    struct.pack_into("<HHIQHHI", raw, 0x3400-24, len(payload), 0x3300, crc(payload), 0x100, 2, len(source), 0)
    return bytes(raw)


class StoreTests(CaseTests):
    def test_bad_client_and_deep_page_never_yield_properties(self):
        valid = pst()
        self.write("wrong-client.pst", valid[:8]+b"XX"+valid[10:])
        self.write("deep.pst", pst(error="depth"))
        self.write("truncated.pst", valid[:112])
        self.ingest()
        self.assertEqual(len(self.values("pst_summary")), 3)
        self.assertTrue(all(r["partial"] and not r["messages"] for r in self.values("pst_summary")))
        self.assertFalse(self.facts("pst_message"))

    def test_readable_quota_skips_xxblock_but_counts_all_nodes(self):
        self.write("indirect.pst", pst(error="xxblock"))
        with patch.object(desktop_mail, "MAX_MESSAGES", 1):
            self.ingest()
        summary, = self.values("pst_summary")
        self.assertEqual((summary["messages"], summary["readable_messages"], summary["partial"]), (2, 1, True))
        row, = self.values("pst_message")
        self.assertEqual((row["message_index"], row["subject"]), (2, "主题"))

    def test_version_36_compressed_pc_and_corrupt_block_integrity(self):
        data = store_4k()
        self.write("modern.ost", data)
        broken = bytearray(data)
        broken[0x3202] ^= 0xff
        self.write("corrupt.pst", bytes(broken))
        self.ingest()
        self.assertCountEqual([(r["page_size"], r["partial"]) for r in self.values("pst_summary")],
                              [(4096, False), (4096, True)])
        rows = self.values("pst_message")
        valid, = [r for r in rows if not r["partial"]]
        self.assertEqual((valid["subject"], valid["block_offset"]), ("主题", 0x3200))
        damaged, = [r for r in rows if r["partial"]]
        self.assertNotIn("subject", damaged)
        self.assertIn("CRC", damaged["reason"])

    def test_fixed_permutation_and_cyclic_vectors(self):
        # Independently encoded single-property PC with a key crossing a byte carry.
        # Do not generate test ciphertext from the implementation under test.
        permute = "4c41ff934c41414141414141a6136e41aa41414125418841264141414609e5e5624141417f41744196414c41"
        cyclic = "253da9357cad24b5b558e6022f7a6d7825847fd903bd3a3474a6b5c56e95c06fe79ab1e42a22c4b682957e17"
        self.write("permuted.pst", pst(crypt=1, payload=bytes.fromhex(permute)))
        self.write("cyclic.ost", pst(crypt=2, payload=bytes.fromhex(cyclic), bid=0x321234abcc))
        self.ingest()
        self.assertCountEqual([r["crypt_method"] for r in self.values("pst_summary")], [1, 2])
        self.assertEqual([(r["subject"], r["partial"]) for r in self.values("pst_message")],
                         [("主题", False), ("主题", False)])

    def test_subnode_resolution_bad_hid_and_unexpanded_compressed_body(self):
        sub = bytearray(property_context())
        struct.pack_into("<I", sub, 24, 0x11f)
        self.write("subnode.pst", pst(payload=sub, subnode=True))
        struct.pack_into("<I", sub, 24, 0x10020)  # HID for an unavailable second heap block.
        struct.pack_into("<HHI", sub, 60, 0x1009, 0x102, 0x100)
        self.write("incomplete.pst", pst(payload=sub))
        self.ingest()
        rows = self.values("pst_message")
        self.assertTrue(all(r["sender_name"] == "Sender" for r in rows))
        self.assertEqual([r["subject"] for r in rows if not r["partial"]], ["独立主题"])
        broken, = [r for r in rows if r["partial"]]
        self.assertNotIn("subject", broken)
        self.assertNotIn("message_delivery_utc", broken)
        self.assertEqual(len(broken["issues"]), 2)

    def test_ansi_unicode_root_leaf_heap_and_filetime(self):
        for version, name in ((14, "legacy.pst"), (15, "legacy.ost"), (23, "renamed")):
            self.write(name, pst(version))
        self.ingest()
        summaries = self.values("pst_summary")
        self.assertCountEqual([(r["version"], r["format"]) for r in summaries],
                              [(14, "ANSI"), (15, "ANSI"), (23, "Unicode")])
        for item in summaries:
            self.assertFalse(item["partial"], item)
            self.assertEqual((item["crypt_method"], item["declared_size"], item["nbt_root"], item["bbt_root"]),
                             (0, 0x5000, 0x4600, 0x4800))
            self.assertEqual((item["folders"], item["messages"], item["associated_messages"]), (1, 1, 0))
        rows = self.values("pst_message")
        self.assertCountEqual([r["subject"] for r in rows], ["Title", "Title", "主题"])
        for row in rows:
            self.assertEqual((row["nid"], row["bid_data"], row["block_offset"], row["partial"]),
                             (0x200024, 0x100, 0x4c00, False))
            self.assertEqual((row["sender_name"], row["sender_email"], row["display_to"]),
                             ("Sender", "s@example.invalid", "Reader"))
            self.assertTrue(row["client_submit_utc"].endswith("Z") and row["message_delivery_utc"].endswith("Z"))
            self.assertEqual(instant(row["client_submit_utc"], "iso"), (1704067200, 123456700))
            self.assertEqual(instant(row["message_delivery_utc"], "iso"), (1704067201, 987654300))

    def test_partial_tree_bad_root_unknown_encoding_and_indirection(self):
        for error in ("cycle", "root", "xblock"):
            self.write(error+".pst", pst(error=error))
        self.write("opaque.ost", pst(crypt=0x10))
        self.ingest()
        summaries = self.values("pst_summary")
        self.assertEqual(len(summaries), 4)
        self.assertTrue(all(r["partial"] for r in summaries))
        opaque, = [r for r in summaries if r["crypt_method"] == 0x10]
        self.assertTrue(opaque["encrypted"])
        store, = [r for r in summaries if r["associated_messages"]]
        self.assertEqual((store["folders"], store["messages"], store["associated_messages"]), (1, 2, 1))
        rows = self.values("pst_message")
        indirect, = [r for r in rows if r["nid"] == 0x100028]
        self.assertEqual((indirect["bid_data"], indirect["block_offset"], indirect["partial"]), (0x106, 0x4e00, True))
        self.assertNotIn("subject", indirect)
        self.assertEqual([r["subject"] for r in rows if "subject" in r], ["主题"])
