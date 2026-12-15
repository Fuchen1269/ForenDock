"""Synthetic, little-endian TL objects independent of the decoder's tables."""
import hashlib
import json
import struct
import unittest

from forendock.mobile.telegram_tl import (
    MAX_BLOB, TLReader, decode_identity, decode_media, decode_message,
)


def tl_string(value):
    raw = value.encode() if isinstance(value, str) else value
    n = len(raw)
    prefix = bytes([n]) if n <= 253 else b"\xfe" + n.to_bytes(3, "little")
    return prefix + raw + bytes(-(len(prefix) + n) % 4)


def vector(items):
    return struct.pack("<Ii", 0x1cb5c415, len(items)) + b"".join(items)


def peer(kind, ident):
    tag = {"chat": 0x36c6019a, "user": 0x59511722, "channel": 0xa2a5371e}[kind]
    return struct.pack("<Iq", tag, ident)


def entity(offset, length, url=None):
    if url is None:
        return struct.pack("<Iii", 0x6ed02538, offset, length)
    return struct.pack("<Iii", 0x76a6d327, offset, length) + tl_string(url)


def webpage(url, title, site_name="Example", description="Details"):
    return (struct.pack("<IIIIq", 0xddf10c3b, 0, 0xe89c45b2, 14, 2**56 + 77)
            + tl_string(url) + tl_string("site.test") + struct.pack("<i", -52)
            + tl_string(site_name) + tl_string(title) + tl_string(description))


def message(mid=7, peer_kind="chat", peer_id=23, date=100, text="hello", *,
            sender=None, edit_date=None, media=b"", entities=(), constructor=0x38116ee0,
            reply=b"", fwd=b""):
    flags = ((4 if fwd else 0) | (8 if reply else 0) | (128 if entities else 0)
             | (256 if sender is not None else 0) | (512 if media else 0)
             | (32768 if edit_date is not None else 0))
    body = struct.pack("<II", constructor, flags)
    if constructor not in {0x58ae39c9, 0xbce383d2, 0x85d6cbe2, 0x38116ee0,
                           0x76bec211, 0x1e4c8a69, 0xa66c7efc}:
        body += bytes(4)
    body += struct.pack("<i", mid)
    if sender is not None:
        body += peer("user", sender)
    body += peer(peer_kind, peer_id) + fwd + reply + struct.pack("<i", date)
    body += tl_string(text) + media
    if entities:
        body += vector(entities)
    if edit_date is not None:
        body += struct.pack("<i", edit_date)
    return body


class TelegramTLTests(unittest.TestCase):
    def complete(self, data, decode=decode_message):
        obj = decode(data)
        self.assertEqual(obj["unknowns"], [])
        self.assertEqual((obj["consumed"], obj["unread"]), (len(data), 0))
        self.assertEqual(obj["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(json.loads(json.dumps(obj, allow_nan=False)), obj)
        return obj

    def issue(self, data, error, *, queue="layout_queue", decode=decode_message):
        obj = decode(data)
        self.assertEqual(obj["consumed"] + obj["unread"], len(data))
        self.assertEqual(obj["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual([(u["queue"], u["error"]) for u in obj["unknowns"]], [(queue, error)])
        return obj

    def test_primitives_lengths_and_zero_padding(self):
        for n in (0, 1, 2, 3, 4, 252, 253, 254, 255, 256, 257, 2**16 + 1):
            with self.subTest(n=n):
                raw = b"\xff" * n
                encoded = tl_string(raw)
                self.assertEqual(len(encoded) % 4, 0)
                reader = TLReader(encoded + struct.pack("<iqd", -2**31, 2**63-1, 0.375))
                self.assertEqual(reader.bytes(), raw)
                self.assertEqual(reader.pos, len(encoded))
                self.assertEqual((reader.int32(), reader.int64(), reader.double()), (-2**31, 2**63-1, 0.375))
        self.assertEqual(TLReader(b"\x03abc").string(), "abc")
        for value in (b"\xffabc", b"\xfe\x03\0\0abc\0", b"\xfe\xff\xff\xff",
                      b"\xfe\x02", b"\x02ab", b"\x02abx", b"\x01\xff\0\0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                TLReader(value).string()
        for f in (float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                TLReader(struct.pack("<d", f)).double()

    def test_message_layouts_preserve_namespaces_signs_and_long_utf8(self):
        value = " \t原文🌏\n" * 51 + "token=not-a-real-value\x00"
        for code in (0x38116ee0, 0x85d6cbe2, 0x76bec211, 0x1e4c8a69, 0xa66c7efc, 0x2357bf25,
                     0x94345242, 0xeabcdd4d, 0x9815cec8, 0x95ef6f2b, 0x7600b9d3):
            for kind in ("chat", "user", "channel"):
                with self.subTest(code=hex(code), kind=kind):
                    ident = -(2**60 + 1)
                    obj = self.complete(message(-3, kind, ident, 20, value, sender=0, edit_date=20,
                                                constructor=code))
                    self.assertEqual(obj["id"], -3)
                    self.assertEqual(obj["peer"], f"{kind}:{ident}")
                    self.assertEqual(obj["from_id"], "user:0")
                    self.assertEqual(obj["date"], obj["edit_date"])
                    self.assertEqual(obj["text"], value)
                    self.assertEqual(obj["constructor"], f"0x{code:08x}")

    def test_older_int32_peers_and_second_flags_group(self):
        legacy = (struct.pack("<IIiIiIiIi", 0xbce383d2, 0x900, 12, 0x9db1bc6d, -42,
                              0xbddde532, -23, 127, 500) + tl_string("旧"))
        obj = self.complete(legacy)
        self.assertEqual((obj["peer"], obj["from_id"], obj["via_bot_id"]), ("channel:-23", "user:-42", 127))
        new = (struct.pack("<IIIi", 0x95ef6f2b, 0x30000400, 0x1005, 12)
               + struct.pack("<i", 25) + tl_string("rank") + peer("chat", 3) + peer("channel", -1)
               + struct.pack("<qi", -2**59, 1000) + tl_string("new")
               + struct.pack("<iiq", 4, 2, 2**50))
        obj = self.complete(new)
        self.assertEqual(obj["from_rank"], "rank")
        self.assertEqual(obj["from_boosts_applied"], 25)
        self.assertEqual(obj["saved_peer_id"], "channel:-1")
        self.assertEqual(obj["via_business_bot_id"], -2**59)
        self.assertEqual((obj["views"], obj["forwards"], obj["effect"]), (4, 2, 2**50))

    def test_legacy_sender_reply_and_forward_fields_are_unboxed(self):
        for code in (0xc09be45f, 0x90dddc11, 0x44f9b43d, 0x452c0e65, 0xf52e6b7f):
            with self.subTest(code=hex(code)):
                data = (struct.pack("<IIiiIi", code, 0x850c, 8, 16, 0xbad0e5bb, 32)
                        + struct.pack("<IIiiii", 0xc786ddcb, 3, 17, 19, -20, 6)
                        + struct.pack("<i", 25) + tl_string("old") + struct.pack("<i", 88))
                if code == 0xf52e6b7f:
                    data += struct.pack("<i", 9)
                obj = self.complete(data + struct.pack("<i", 26))
                self.assertEqual((obj["peer"], obj["from_id"]), ("chat:32", "user:16"))
                self.assertEqual(obj["reply_to"]["reply_to_msg_id"], 6)
                self.assertEqual(obj["fwd_from"]["from_id"], "user:17")
                self.assertEqual(obj["fwd_from"]["channel_id"], "channel:-20")
                self.assertEqual((obj["views"], obj["edit_date"]), (88, 26))
        data = (struct.pack("<IIiiIii", 0x9e19a1f6, 0x109, 37, 10, 0xbad0e5bb, 11, 19)
                + struct.pack("<iI", 25, 0x94bd38ed))
        self.assertEqual(self.complete(data)["reply_to"]["reply_to_msg_id"], 19)

    def test_reply_forward_and_embedded_quote(self):
        fwd = (struct.pack("<II", 0x4e4df4bb, 0x33d) + peer("channel", 100) + tl_string("alias")
               + struct.pack("<ii", 75, 90) + tl_string("作者") + peer("chat", -5)
               + struct.pack("<i", 8) + peer("user", 27) + tl_string("saved"))
        reply = (struct.pack("<IIi", 0xafbc09db, 0x7f3, 34) + peer("chat", -400) + fwd
                 + struct.pack("<Ii", 0x3ded6320, 7) + tl_string("🧊链接")
                 + vector([entity(2, 2, "https://example.test/one")]) + struct.pack("<i", 10))
        obj = self.complete(message(reply=reply, fwd=fwd, sender=9))
        self.assertEqual(obj["from_id"], "user:9")
        self.assertEqual(obj["fwd_from"]["from_id"], "channel:100")
        self.assertEqual(obj["fwd_from"]["saved_from_peer"], "chat:-5")
        self.assertEqual(obj["fwd_from"]["saved_from_id"], "user:27")
        header = obj["reply_to"]
        self.assertEqual(header["reply_to_msg_id"], 34)
        self.assertEqual(header["reply_to_peer_id"], "chat:-400")
        self.assertEqual(header["reply_from"], obj["fwd_from"])
        self.assertEqual(header["reply_media"]["type"], "empty")
        self.assertEqual(header["quote_offset"], 10)
        self.assertEqual(header["quote_entities"][0]["text"], "链接")
        old = self.complete(message(reply=struct.pack("<IIi", 0xa6d57763, 0, 12),
                                    fwd=struct.pack("<IIi", 0x5f777dce, 0, 70)))
        self.assertEqual(old["reply_to"]["reply_to_msg_id"], 12)
        self.assertEqual(old["fwd_from"]["date"], 70)

    def test_entities_and_webpage_keep_display_and_target_separate(self):
        url = "https://example.test/sha256"
        target = "https://example.test/文档?x=1&y=2"
        text = f"🧩 {url} 入口"
        media = webpage(url, "标题🧩", site_name="站点", description="原始说明")
        data = message(text=text, media=media, entities=[entity(3, len(url)), entity(4+len(url), 2, target)])
        obj = self.complete(data)
        self.assertEqual([e["url"] for e in obj["entities"]], [url, target])
        self.assertEqual([e["text"] for e in obj["entities"]], [url, "入口"])
        page = obj["media"]["webpage"]
        self.assertEqual((page["title"], page["description"], page["site_name"]), ("标题🧩", "原始说明", "站点"))
        self.assertEqual((page["url"], page["display_url"], page["hash"]), (url, "site.test", -52))
        self.assertEqual(self.complete(media, decode_media)["media"], obj["media"])
        self.assertEqual(self.complete(data, decode_media), obj)
        legacy = struct.pack("<II", 0xa32dd600, 0xfa64e172) + media[12:]
        self.assertEqual(self.complete(legacy, decode_media)["media"]["webpage"]["title"], "标题🧩")
        url_only = self.complete(message(text=url, entities=[entity(0, len(url))]))
        self.assertNotIn("media", url_only)
        self.assertEqual(url_only["entities"][0]["url"], url)
        pending = struct.pack("<IIq", 0xa32dd600, 0xeb1477e8, 9876)
        self.assertNotIn("title", self.complete(pending, decode_media)["media"]["webpage"])

    def test_document_attributes_thumbs_and_empty_document(self):
        name = "报告⚙️.zip"
        attrs = [struct.pack("<I", 0x15590068) + tl_string(name),
                 struct.pack("<IIdiid", 0x43c57c48, 16, 1.125, 640, 480, 0.75)]
        thumb = struct.pack("<I", 0xe0b0bc2e) + tl_string(b"i") + tl_string(b"\x00\xff")
        doc = (struct.pack("<IIqq", 0x8fd4c4d8, 1, 2**55, -90) + tl_string(b"\xff\x01")
               + struct.pack("<i", 80) + tl_string("application/zip") + struct.pack("<q", 2**36)
               + vector([thumb]) + struct.pack("<i", 2) + vector(attrs))
        for tag in (0x9cb070d7, 0x4cf4d72d, 0xdd570bd5, 0x52d8ccd9):
            with self.subTest(tag=hex(tag)):
                media = struct.pack("<II", tag, 5) + doc + struct.pack("<i", 10)
                result = self.complete(message(media=media, edit_date=110))["media"]
                self.assertEqual(result["filename"], name)
                self.assertEqual((result["type"], result["id"], result["ttl_seconds"]), ("document", 2**55, 10))
                detail = result["document"]
                self.assertEqual((detail["size"], detail["access_hash"], detail["file_reference"]), (2**36, -90, "ff01"))
                self.assertEqual(detail["thumbs"][0]["bytes"], "00ff")
                self.assertEqual(detail["attributes"][1]["duration"], 1.125)
        raw = struct.pack("<IIIq", 0x52d8ccd9, 1, 0x36f8c871, -99)
        empty = self.complete(raw, decode_media)["media"]
        self.assertEqual(empty["id"], -99)
        self.assertNotIn("filename", empty)

    def test_photo_sizes(self):
        size = struct.pack("<I", 0x75c78e60) + tl_string("x") + struct.pack("<iii", 800, 600, 4097)
        vid = struct.pack("<II", 0xde33b094, 1) + tl_string("v") + struct.pack("<iiid", 60, 40, 100, 1.5)
        photo = (struct.pack("<IIqq", 0xfb197a65, 2, -13, 2**59) + tl_string(b"")
                 + struct.pack("<i", 66) + vector([size]) + vector([vid]) + struct.pack("<i", 3))
        for code in (0x695150d7, 0xe216eb63):
            media = struct.pack("<II", code, 9) + photo
            result = self.complete(media, decode_media)["media"]
            self.assertEqual((result["type"], result["id"]), ("photo", -13))
            self.assertEqual(result["photo"]["sizes"][0]["size"], 4097)
            self.assertEqual(result["photo"]["video_sizes"][0]["video_start_ts"], 1.5)
        empty = struct.pack("<IIIq", 0x695150d7, 1, 0x2331b22d, -79)
        self.assertEqual(self.complete(empty, decode_media)["media"]["id"], -79)

    def test_service_messages_distinguish_actions_from_user_text(self):
        for code in (0x286fa604, 0x2b085862, 0xd3d28540, 0x7a800e0a):
            wire = (struct.pack("<IIi", code, 256, 7) + peer("user", 19) + peer("chat", 3)
                    + struct.pack("<iI", 100, 0xbd47cbad) + tl_string("教学组")
                    + vector([struct.pack("<q", 2**49), struct.pack("<q", -49)]))
            obj = self.complete(wire)
            self.assertEqual(obj["kind"], "messageService")
            self.assertNotIn("text", obj)
            self.assertEqual(obj["action"]["type"], "chat_create")
            self.assertEqual(obj["action"]["users"], [2**49, -49])
        wire = (struct.pack("<IIi", 0x7a800e0a, 0x12000200, 8) + peer("channel", 10)
                + peer("user", 12) + struct.pack("<iIi", 90, 0x94bd38ed, 60))
        self.assertEqual(self.complete(wire)["action"]["type"], "pin_message")

    def test_identity_probes(self):
        user = (struct.pack("<IIIqq", 0xb1b8cc83, 0x7f, 0, -202, -2**59)
                + b"".join(map(tl_string, ["小", "杨", "y", "+001"]))
                + struct.pack("<IIi", 0x4f11bae1, 0x8c703f, 120))
        obj = self.complete(user, decode_identity)
        self.assertEqual((obj["peer"], obj["first_name"], obj["phone"]), ("user:-202", "小", "+001"))
        self.assertEqual(obj["status"]["was_online"], 120)
        chat = (struct.pack("<IIq", 0x41cbf256, 0, 202) + tl_string("课题")
                + struct.pack("<Iiii", 0x37c1011c, 2, 90, 1))
        self.assertEqual(self.complete(chat, decode_identity)["peer"], "chat:202")
        channel = (struct.pack("<IIIq", 0x7ad15240, 64, 0, 202) + tl_string("频道")
                   + tl_string("channel") + struct.pack("<Ii", 0x37c1011c, 90))
        self.assertEqual(self.complete(channel, decode_identity)["peer"], "channel:202")
        forbidden = struct.pack("<Iq", 0x6592a1a7, -202) + tl_string("已离开")
        self.assertEqual(self.complete(forbidden, decode_identity)["title"], "已离开")

    def test_unknowns_keep_offsets_and_partial_values(self):
        unknown = struct.pack("<I", 0xdeadbeef)
        for raw, offset in ((unknown + b"tail", 0), (message(media=unknown), len(message())),
                            (message(reply=unknown), 24), (message(entities=[unknown]), len(message()) + 8)):
            bad = self.issue(raw, "unknown_constructor", queue="version_queue")
            self.assertEqual(bad["unknowns"][0]["offset"], offset)
            self.assertEqual(bad["unknowns"][0]["constructor"], "0xdeadbeef")
        self.assertEqual(bad["text"], "hello")
        for raw in (struct.pack("<II", 0x38116ee0, 0x80000000), struct.pack("<III", 0x9815cec8, 0, 1 << 18),
                    message(media=struct.pack("<II", 0xddf10c3b, 1 << 7))):
            self.issue(raw, "unknown_flags_or_trailing")
        raw = message(text="原始正文")
        tail = self.issue(raw + b"\0\0\0\0", "unknown_flags_or_trailing")
        self.assertEqual((tail["text"], tail["unread"], tail["unknowns"][0]["offset"]), ("原始正文", 4, len(raw)))
        obj = self.issue(message(edit_date=99), "edit_before_send", queue="clock_anomaly")
        self.assertEqual((obj["date"], obj["edit_date"]), (100, 99))
        both = decode_message(message(edit_date=99) + b"x")
        self.assertEqual([x["queue"] for x in both["unknowns"]], ["clock_anomaly", "layout_queue"])

    def test_truncated_structures_do_not_scan_for_later_objects(self):
        valid = message(entities=[entity(0, 4)], media=webpage("https://example.test", "完整"),
                        reply=struct.pack("<IIi", 0xafbc09db, 16, 7), edit_date=100)
        for end in range(len(valid)):
            with self.subTest(end=end):
                self.issue(valid[:end], "truncated")
        self.issue(bytes(MAX_BLOB + 1), "blob_limit")
        blob = message(entities=[entity(0, 1)])
        for count in (-1, 4097, 2**31-1):
            self.issue(blob[:-16] + struct.pack("<i", count) + blob[-12:], "vector_limit")
        self.issue(message(text=b"\xff"), "invalid_utf8")
        self.issue(message(text="ok")[:-1] + b"X", "invalid_padding")

    def test_entity_bounds_and_total_text_budget(self):
        for offset, length in ((0, 1), (-1, 2), (0, -1), (2, 9), (1, 1)):
            self.issue(message(text="🍉", entities=[entity(offset, length)]), "entity_range")
        text = "测" * 32768
        self.issue(message(text=text, entities=[entity(0, len(text))] * 65), "entity_span_limit")
