"""Read bounded Telegram TL objects from an already selected Android database row.

Layouts follow core.telegram.org/mtproto/serialize, /constructor/message and
Telegram Android's TLRPC.java and tl/legacy/TL_legacy_message.java. The layer
numbers below label wire layouts, not the app version that wrote a row.
There is no recursive generic TL dispatch. The deepest supported chain is
message → reply → media → webpage → document → thumbnail → sizes.
Unknown fields stop the cursor. We never search the tail for a plausible ID.
"""
from __future__ import annotations

import hashlib
import math
import struct


MAX_BLOB = 2 * 1024**2
MAX_ITEMS = 4096
VECTOR = 0x1cb5c415
LAYOUT = "unknown_flags_or_trailing"
MESSAGES = {
    0xc09be45f: 68, 0x90dddc11: 72, 0x44f9b43d: 104, 0x452c0e65: 117, 0xf52e6b7f: 118,
    0x58ae39c9: 123, 0xbce383d2: 131, 0x85d6cbe2: 135, 0x38116ee0: 169,
    0x76bec211: 173, 0x1e4c8a69: 175, 0xa66c7efc: 176, 0xa4e97f37: 179,
    0x2357bf25: 179, 0xbde09c2e: 180, 0x94345242: 195, 0x96fdbbe9: 199,
    0xeabcdd4d: 205, 0x9815cec8: 216, 0xb92f76cf: 220, 0x9cb490e9: 222,
    0x3ae56482: 224, 0x95ef6f2b: 226, 0x7600b9d3: 237,
}
SERVICE = {0x9e19a1f6: 118, 0x286fa604: 123, 0x2b085862: 195, 0xd3d28540: 204, 0x7a800e0a: 237}
PEERS = {0x59511722: "user", 0x36c6019a: "chat", 0xa2a5371e: "channel"}
PEERS32 = {0x9db1bc6d: "user", 0xbad0e5bb: "chat", 0xbddde532: "channel"}
ENTITIES = {
    0x6ed02538: "url", 0x76a6d327: "text_url", 0xfa04579d: "mention",
    0x6f635b0d: "hashtag", 0x6cef8ac7: "bot_command", 0x64e475c2: "email",
    0xbd610bc9: "bold", 0x826f8b60: "italic", 0x28a20571: "code",
    0x73924be0: "pre", 0xdc7b1140: "mention_name", 0x9b69e34b: "phone",
    0x4c4e743f: "cashtag", 0x9c4e7e8b: "underline", 0xbf0693d4: "strike",
    0x761e6af4: "bank_card", 0x32ca960f: "spoiler", 0xc8cf05f8: "custom_emoji",
    0xf1ccaaac: "blockquote", 0xbb92ba95: "unknown",
}
REPLY_MASKS = {
    0xa6d57763: 0xf, 0x3d5c1693: 0xff, 0x6eebcabd: 0x3ff, 0xafbc09db: 0x7ff,
    0x6917560b: 0xfff, 0x1b97dd66: 0x3fff, 0xddb5ab75: 0x7fff,
}
FORWARD_MASKS = {
    0xc786ddcb: 7, 0xfadff4ac: 15, 0xec338270: 0x3f, 0x353a686b: 0x7f,
    0x5f777dce: 0xfd, 0x4e4df4bb: 0xffd,
}
DOCUMENT_MASKS = {
    0x9cb070d7: 0x1d, 0x4cf4d72d: 0x1fd, 0xdd570bd5: 0x1fd,
    0xdbbdf614: 0x3fd, 0x52d8ccd9: 0x7fd,
}


class _Invalid(ValueError):
    def __init__(self, error, offset, **details):
        super().__init__(error)
        queue = "version_queue" if error == "unknown_constructor" else "layout_queue"
        self.issue = dict(queue=queue, error=error, offset=offset, **details)


def _tag(value):
    return f"0x{value:08x}"


class TLReader:
    """Single little-endian cursor with shared budgets across nested vectors."""

    def __init__(self, data: bytes):
        if len(data) > MAX_BLOB:
            raise _Invalid("blob_limit", 0)
        self.data = data
        self.pos = 0
        self.items_left = MAX_ITEMS
        self.spans = {}
        self.constructors = {}
        # Repeated overlapping UTF-16 entity spans could otherwise expand a
        # small blob into gigabytes, even with a limit on the entity count.
        self.span_bytes_left = 2 * MAX_BLOB

    def _take(self, n):
        start = self.pos
        if n < 0 or n > len(self.data) - start:
            raise _Invalid("truncated", start, required=n)
        self.pos += n
        return start

    def uint32(self):
        return struct.unpack_from("<I", self.data, self._take(4))[0]

    def int32(self):
        return struct.unpack_from("<i", self.data, self._take(4))[0]

    def int64(self):
        return struct.unpack_from("<q", self.data, self._take(8))[0]

    def double(self):
        value = struct.unpack_from("<d", self.data, self._take(8))[0]
        if not math.isfinite(value):
            raise _Invalid("non_finite_double", self.pos - 8)
        return value

    def bytes(self):
        start = self._take(1)
        n = self.data[start]
        if n == 254:
            self._take(3)
            n = int.from_bytes(self.data[start+1:start+4], "little")
            if n < 254:
                raise _Invalid("noncanonical_length", start)
        elif n == 255:
            raise _Invalid("invalid_length", start)
        body = self._take(n)
        end = self._take((start - self.pos) % 4)
        if any(self.data[end:self.pos]):
            raise _Invalid("invalid_padding", end)
        return self.data[body:end]

    def string(self):
        start = self.pos
        raw = self.bytes()
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _Invalid("invalid_utf8", start + (4 if len(raw) >= 254 else 1) + exc.start) from exc

    def _hex(self):
        return self.bytes().hex()

    def _constructor(self, allowed):
        code = self.uint32()
        tag = _tag(code)
        self.constructors[tag] = self.constructors.get(tag, 0) + 1
        if code not in allowed:
            raise _Invalid("unknown_constructor", self.pos - 4, constructor=_tag(code))
        return code

    def _flags(self, obj, mask, key="flags"):
        flags = obj[key] = self.uint32()
        if flags & ~mask:
            raise _Invalid(LAYOUT, self.pos - 4, constructor=obj["constructor"],
                           field=key, unknown_bits=flags & ~mask)
        return flags

    def _optional(self, obj, flags, *fields):
        # Ordered per wire layout, including pairs sharing a flag bit.
        for bit, name, read in fields:
            if flags & (1 << bit):
                if read is None:
                    raise _Invalid(LAYOUT, self.pos, constructor=obj["constructor"], field=name)
                start = self.pos
                obj[name] = read()
                if obj is getattr(self, "root", None):
                    self.spans[name] = [start, self.pos]

    def vector(self, read):
        self._constructor((VECTOR,))
        count = self.int32()
        if not 0 <= count <= self.items_left:
            raise _Invalid("vector_limit", self.pos - 4, count=count)
        if count > (len(self.data) - self.pos) // 4:
            raise _Invalid("truncated", self.pos, count=count)
        self.items_left -= count
        return [read() for _ in range(count)]


class _Decoder(TLReader):
    def peer(self):
        code = self._constructor(PEERS.keys() | PEERS32.keys())
        if code in PEERS:
            return f"{PEERS[code]}:{self.int64()}"
        return f"{PEERS32[code]}:{self.int32()}"

    def legacy_user(self):
        return f"user:{self.int32()}"

    def entities(self, text):
        utf16 = text.encode("utf-16-le")

        def entity():
            start = self.pos
            code = self._constructor(ENTITIES)
            obj = dict(constructor=_tag(code), type=ENTITIES[code])
            if code == 0xf1ccaaac:
                self._flags(obj, 1)
            offset = obj["offset"] = self.int32()
            length = obj["length"] = self.int32()
            left, right = 2 * offset, 2 * (offset + length)
            if not 0 <= left <= right <= len(utf16):
                raise _Invalid("entity_range", start, constructor=_tag(code))
            self.span_bytes_left -= right - left
            if self.span_bytes_left < 0:
                raise _Invalid("entity_span_limit", start, constructor=_tag(code))
            try:
                obj["text"] = utf16[left:right].decode("utf-16-le")
            except UnicodeDecodeError as exc:
                raise _Invalid("entity_range", start, constructor=_tag(code)) from exc
            if obj["type"] == "url":
                obj["url"] = obj["text"]
            elif obj["type"] == "text_url":
                obj["url"] = self.string()
            elif obj["type"] == "pre":
                obj["language"] = self.string()
            elif obj["type"] == "mention_name":
                obj["user_id"] = self.int64()
            elif obj["type"] == "custom_emoji":
                obj["document_id"] = self.int64()
            return obj

        return self.vector(entity)

    def forward(self):
        code = self._constructor(FORWARD_MASKS)
        obj = dict(constructor=_tag(code))
        flags = self._flags(obj, FORWARD_MASKS[code])
        sender = self.peer if code in {0x5f777dce, 0x4e4df4bb} else self.legacy_user
        self._optional(obj, flags, (0, "from_id", sender), (5, "from_name", self.string))
        obj["date"] = self.int32()
        if flags & 2:
            obj["channel_id"] = f"channel:{self.int32()}"
        self._optional(obj, flags, (2, "channel_post", self.int32), (3, "post_author", self.string),
                       (4, "saved_from_peer", self.peer), (4, "saved_from_msg_id", self.int32),
                       (8, "saved_from_id", self.peer), (9, "saved_from_name", self.string),
                       (10, "saved_date", self.int32), (6, "psa_type", self.string))
        return obj

    def reply(self):
        code = self._constructor(REPLY_MASKS)
        obj = dict(constructor=_tag(code))
        flags = self._flags(obj, REPLY_MASKS[code])
        if code == 0xa6d57763 or flags & 16:
            obj["reply_to_msg_id"] = self.int32()
        self._optional(obj, flags, (0, "reply_to_peer_id", self.peer), (5, "reply_from", self.forward),
                       (8, "reply_media", self.media), (1, "reply_to_top_id", self.int32),
                       (6, "quote_text", self.string),
                       (7, "quote_entities", lambda: self.entities(obj.get("quote_text", ""))),
                       (10, "quote_offset", self.int32), (11, "todo_item_id", self.int32),
                       (12, "poll_option", self._hex), (14, "quote_rich", None))
        return obj

    def photo_size(self):
        code = self._constructor((0xe17e23c, 0x75c78e60, 0x21e1ad6, 0xe0b0bc2e, 0xfa3efb95, 0xd8214d41))
        obj = dict(constructor=_tag(code), type=self.string())
        if code in {0x75c78e60, 0x21e1ad6, 0xfa3efb95}:
            obj.update(w=self.int32(), h=self.int32())
        if code == 0x75c78e60:
            obj["size"] = self.int32()
        elif code == 0xfa3efb95:
            obj["sizes"] = self.vector(self.int32)
        elif code != 0xe17e23c:
            obj["bytes"] = self._hex()
        return obj

    def video_size(self):
        code = self._constructor((0xde33b094,))
        obj = dict(constructor=_tag(code))
        flags = self._flags(obj, 1)
        obj.update(type=self.string(), w=self.int32(), h=self.int32(), size=self.int32())
        self._optional(obj, flags, (0, "video_start_ts", self.double))
        return obj

    def photo(self):
        code = self._constructor((0x2331b22d, 0xfb197a65))
        obj = dict(constructor=_tag(code))
        if code == 0x2331b22d:
            obj["id"] = self.int64()
            return obj
        flags = self._flags(obj, 3)
        obj.update(id=self.int64(), access_hash=self.int64(), file_reference=self._hex(),
                   date=self.int32(), sizes=self.vector(self.photo_size))
        if flags & 2:
            obj["video_sizes"] = self.vector(self.video_size)
        obj["dc_id"] = self.int32()
        return obj

    def attribute(self):
        code = self._constructor((0x15590068, 0x6c37c15c, 0x11b58939, 0x9801d2f7, 0x43c57c48, 0x9852f9c6))
        obj = dict(constructor=_tag(code))
        if code == 0x15590068:
            obj["file_name"] = self.string()
        elif code == 0x6c37c15c:
            obj.update(w=self.int32(), h=self.int32())
        elif code == 0x43c57c48:
            flags = self._flags(obj, 0x3f)
            obj.update(duration=self.double(), w=self.int32(), h=self.int32())
            self._optional(obj, flags, (2, "preload_prefix_size", self.int32),
                           (4, "video_start_ts", self.double), (5, "video_codec", self.string))
        elif code == 0x9852f9c6:
            flags = self._flags(obj, 0x407)
            obj["duration"] = self.int32()
            self._optional(obj, flags, (0, "title", self.string), (1, "performer", self.string),
                           (2, "waveform", self._hex))
        return obj

    def document(self):
        code = self._constructor((0x36f8c871, 0x8fd4c4d8, 0x1e87342b))
        obj = dict(constructor=_tag(code))
        if code == 0x36f8c871:
            obj["id"] = self.int64()
            return obj
        flags = self._flags(obj, 3)
        obj.update(id=self.int64(), access_hash=self.int64(), file_reference=self._hex(),
                   date=self.int32(), mime_type=self.string(),
                   size=self.int64() if code == 0x8fd4c4d8 else self.int32())
        if flags & 1:
            obj["thumbs"] = self.vector(self.photo_size)
        if flags & 2:
            obj["video_thumbs"] = self.vector(self.video_size)
        obj["dc_id"] = self.int32()
        obj["attributes"] = self.vector(self.attribute)
        return obj

    def webpage(self):
        code = self._constructor((0xe89c45b2, 0xfa64e172, 0x5f07b4bc, 0xa31ea0b5, 0x211a1788, 0xb0d13e47,
                                  0xeb1477e8, 0xc586da1c, 0xd41a5167))
        obj = dict(constructor=_tag(code))
        if code == 0xd41a5167:
            obj["url"] = self.string()
            return obj
        if code in {0x211a1788, 0xb0d13e47, 0xeb1477e8, 0xc586da1c}:
            flags = self._flags(obj, 1) if code in {0x211a1788, 0xb0d13e47} else 0
            obj["id"] = self.int64()
            self._optional(obj, flags, (0, "url", self.string))
            if code in {0xb0d13e47, 0xc586da1c}:
                obj["date"] = self.int32()
            return obj
        mask = {0xe89c45b2: 0x77ff, 0xfa64e172: 0xfff, 0x5f07b4bc: 0x7ff, 0xa31ea0b5: 0x1ff}[code]
        flags = self._flags(obj, mask)
        obj.update(id=self.int64(), url=self.string(), display_url=self.string())
        if code != 0xa31ea0b5:
            obj["hash"] = self.int32()
        self._optional(obj, flags, (0, "type", self.string), (1, "site_name", self.string),
                       (2, "title", self.string), (3, "description", self.string),
                       (4, "photo", self.photo), (5, "embed_url", self.string),
                       (5, "embed_type", self.string), (6, "embed_width", self.int32),
                       (6, "embed_height", self.int32), (7, "duration", self.int32),
                       (8, "author", self.string), (9, "document", self.document),
                       (11, "documents", lambda: self.vector(self.document)),
                       (10, "cached_page", None), (12, "attributes", None))
        return obj

    def media(self):
        code = self._constructor((*DOCUMENT_MASKS, 0xddf10c3b, 0xa32dd600, 0xe216eb63, 0x695150d7, 0x3ded6320))
        obj = dict(constructor=_tag(code))
        if code == 0x3ded6320:
            obj["type"] = "empty"
        elif code in {0xddf10c3b, 0xa32dd600}:
            if code == 0xddf10c3b:
                self._flags(obj, 0x1b)
            obj.update(type="webpage", webpage=self.webpage())
        elif code in DOCUMENT_MASKS:
            obj["type"] = "document"
            flags = self._flags(obj, DOCUMENT_MASKS[code])
            if flags & 1:
                doc = obj["document"] = self.document()
                obj["id"] = doc["id"]
                names = [a["file_name"] for a in doc.get("attributes", ()) if "file_name" in a]
                if len(names) == 1:
                    obj["filename"] = names[0]
            if flags & 32:
                obj["alt_documents"] = [self.document()] if code == 0x4cf4d72d else self.vector(self.document)
            self._optional(obj, flags, (9, "video_cover", self.photo), (10, "video_timestamp", self.int32),
                           (2, "ttl_seconds", self.int32))
        else:
            obj["type"] = "photo"
            flags = self._flags(obj, 0x1d if code == 0xe216eb63 else 0xd)
            if flags & 1:
                obj["photo"] = self.photo()
                obj["id"] = obj["photo"]["id"]
            self._optional(obj, flags, (2, "ttl_seconds", self.int32), (4, "video", self.document))
        return obj

    def action(self):
        kinds = {
            0xb6aef7b0: "empty", 0x94bd38ed: "pin_message", 0x9fbab604: "history_clear",
            0xb5a1ce5a: "chat_edit_title", 0x95d2ac92: "channel_create", 0xbd47cbad: "chat_create",
            0x15cefd00: "chat_add_user", 0xa43f30cc: "chat_delete_user",
            0x031224c3: "chat_joined_by_link", 0xfae69f56: "custom_action",
        }
        code = self._constructor(kinds)
        obj = dict(constructor=_tag(code), type=kinds[code])
        if code in {0xb5a1ce5a, 0x95d2ac92, 0xbd47cbad}:
            obj["title"] = self.string()
        if code in {0xbd47cbad, 0x15cefd00}:
            obj["users"] = self.vector(self.int64)
        elif code == 0xa43f30cc:
            obj["user_id"] = self.int64()
        elif code == 0x031224c3:
            obj["inviter_id"] = self.int64()
        elif code == 0xfae69f56:
            obj["message"] = self.string()
        return obj

    def replies(self):
        code = self._constructor((0x83d60fc2,))
        obj = dict(constructor=_tag(code))
        flags = self._flags(obj, 15)
        obj.update(replies=self.int32(), replies_pts=self.int32())
        self._optional(obj, flags, (1, "recent_repliers", lambda: self.vector(self.peer)),
                       (0, "channel_id", self.int64), (2, "max_id", self.int32),
                       (3, "read_max_id", self.int32))
        return obj

    def restrictions(self):
        def reason():
            self._constructor((0xd072acb4,))
            return dict(platform=self.string(), reason=self.string(), text=self.string())
        return self.vector(reason)

    def message(self, obj):
        code = self._constructor(MESSAGES.keys() | SERVICE.keys())
        service = code in SERVICE
        layer = SERVICE[code] if service else MESSAGES[code]
        obj["kind"] = "messageService" if service else "message"
        obj["layer"] = layer
        if service:
            mask = 0x8613a  # out, reply, mentioned, media_unread, from_id, silent, post, legacy
            if layer == 118:
                mask |= 1
            if layer >= 195:
                mask |= 1 << 25
            if layer >= 204:
                mask |= (1 << 20) | (1 << 9)
            if layer >= 205:
                mask |= 1 << 28
        else:
            # Ordinary message flags are contiguous up to a layer-dependent
            # bit, apart from reserved bits 0, 12, and (before reactions) 20.
            last = {68: 15, 72: 16, 104: 19, 117: 22, 118: 22, 123: 24,
                    131: 25, 135: 26, 169: 27, 173: 28, 175: 29}.get(layer, 30)
            mask = ((1 << (last + 1)) - 1) & ~0x1001
            if layer <= 135:
                mask &= ~(1 << 20)
            if layer == 68:
                mask |= (1 << 30) | 1  # with_my_score and unread
        flags = self._flags(obj, mask)
        flags2 = 0
        if not service and layer >= 179:
            width = {179: 2, 180: 3, 195: 5, 199: 6, 205: 7, 216: 10, 220: 11,
                     222: 12, 224: 13, 226: 13, 237: 14}[layer]
            flags2 = self._flags(obj, ((1 << width) - 1) | (1 << 19 if layer >= 226 else 0), "flags2")
        obj["out"] = bool(flags & 2)
        obj["id"] = self.int32()
        self.spans["id"] = [self.pos - 4, self.pos]
        self._optional(obj, flags, (8, "from_id", self.legacy_user if layer <= 118 else self.peer),
                       (29, "from_boosts_applied", self.int32))
        self._optional(obj, flags2, (12, "from_rank", self.string))
        start = self.pos
        obj["peer"] = self.peer()
        self.spans["peer"] = [start, self.pos]
        self._optional(obj, flags, (28, "saved_peer_id", self.peer), (2, "fwd_from", self.forward),
                       (11, "via_bot_id", self.int32 if layer <= 131 else self.int64))
        self._optional(obj, flags2, (0, "via_business_bot_id", self.int64), (19, "guestchat_via_from", self.peer))
        if flags & 8:
            obj["reply_to"] = {"reply_to_msg_id": self.int32()} if layer <= 118 else self.reply()
        obj["date"] = self.int32()
        self.spans["date"] = [self.pos - 4, self.pos]
        start = self.pos
        if service:
            obj["action"] = self.action()
            self.spans["action"] = [start, self.pos]
        else:
            obj["text"] = self.string()
            self.spans["text"] = [start, self.pos]
            self._optional(obj, flags, (9, "media", self.media), (6, "reply_markup", None),
                           (7, "entities", lambda: self.entities(obj["text"])),
                           (10, "views", self.int32))
            if layer >= 118:
                self._optional(obj, flags, (10, "forwards", self.int32))
            self._optional(obj, flags, (23, "replies", self.replies), (15, "edit_date", self.int32))
            if "edit_date" in obj and obj["edit_date"] < obj["date"]:
                obj["unknowns"].append(dict(queue="clock_anomaly", error="edit_before_send",
                                            offset=self.pos - 4, constructor=obj["constructor"]))
            self._optional(obj, flags, (16, "post_author", self.string), (17, "grouped_id", self.int64))
        self._optional(obj, flags, (20, "reactions", None), (22, "restriction_reason", self.restrictions),
                       (25, "ttl_period", self.int32))
        if layer >= 176:
            self._optional(obj, flags, (30, "quick_reply_shortcut_id", self.int32))
        self._optional(obj, flags2, (2, "effect", self.int64), (3, "factcheck", None),
                       (5, "report_delivery_until_date", self.int32), (6, "paid_message_stars", self.int64),
                       (7, "suggested_post", None), (10, "schedule_repeat_period", self.int32),
                       (11, "summary_from_language", self.string), (13, "rich_message", None))

    def profile_photo(self, user=False):
        empty, full = (0x4f11bae1, 0x82d1f706) if user else (0x37c1011c, 0x1c6e1c11)
        code = self._constructor((empty, full))
        obj = dict(constructor=_tag(code))
        if code == full:
            flags = self._flags(obj, 7 if user else 3)
            obj["photo_id"] = self.int64()
            self._optional(obj, flags, (1, "stripped_thumb", self._hex))
            obj["dc_id"] = self.int32()
        return obj

    def user_status(self):
        code = self._constructor((0x9d05049, 0xedb93949, 0x8c703f, 0x7b197dc8, 0x541a1d1a, 0x65899777))
        obj = dict(constructor=_tag(code))
        if code == 0xedb93949:
            obj["expires"] = self.int32()
        elif code == 0x8c703f:
            obj["was_online"] = self.int32()
        elif code != 0x9d05049:
            self._flags(obj, 1)
        return obj

    def identity(self, obj):
        # Names are available before optional rights, stories and profile
        # extensions. Preserve the prefix when later fields need a new layout.
        users = {0xb1b8cc83, 0x31774388, 0x020b1422}
        channels = {0x7ad15240, 0x1c32b11c}
        code = self._constructor((*users, *channels, 0xd3bc4b7a, 0x29562865, 0x6592a1a7,
                                  0x41cbf256, 0x17d493d5))
        flags = flags2 = 0
        if code in users:
            flags = self._flags(obj, 0x7ffffc7f)
            flags2 = self._flags(obj, 0x7fff3f, "flags2")
        elif code in channels:
            flags = self._flags(obj, 0x7ffefbe5)
            flags2 = self._flags(obj, 0xffff9f, "flags2")
        elif code == 0x41cbf256:
            flags = self._flags(obj, 0x3844065)
        elif code == 0x17d493d5:
            flags = self._flags(obj, 0x10520)
        kind = "user" if code in users or code == 0xd3bc4b7a else (
            "channel" if code in channels or code == 0x17d493d5 else "chat")
        ident = self.int64()
        obj.update(id=ident, kind=kind, peer=f"{kind}:{ident}")
        if code in users:
            self._optional(obj, flags, (0, "access_hash", self.int64), (1, "first_name", self.string),
                           (2, "last_name", self.string), (3, "username", self.string), (4, "phone", self.string),
                           (5, "photo", lambda: self.profile_photo(True)), (6, "status", self.user_status),
                           (14, "bot_info_version", self.int32), (18, "restriction_reason", self.restrictions),
                           (19, "bot_inline_placeholder", self.string), (22, "lang_code", self.string),
                           (30, "emoji_status", None))
            if flags2 & 0x20d321:
                raise _Invalid(LAYOUT, self.pos, field="user_extensions")
        elif code == 0x6592a1a7:
            obj["title"] = self.string()
        elif code == 0x17d493d5:
            obj.update(access_hash=self.int64(), title=self.string())
            self._optional(obj, flags, (16, "until_date", self.int32))
        elif code == 0x41cbf256 or code in channels:
            self._optional(obj, flags, (13, "access_hash", self.int64))
            obj["title"] = self.string()
            if code in channels:
                self._optional(obj, flags, (6, "username", self.string))
            obj["photo"] = self.profile_photo()
            if code == 0x41cbf256:
                obj.update(participants_count=self.int32(), date=self.int32(), version=self.int32())
                self._optional(obj, flags, (6, "migrated_to", None))
            else:
                obj["date"] = self.int32()
            self._optional(obj, flags, (9, "restriction_reason", self.restrictions), (14, "admin_rights", None),
                           (15, "banned_rights", None), (18, "default_banned_rights", None),
                           (17, "participants_count", self.int32))
            if flags2 & 0x546f91:
                raise _Invalid(LAYOUT, self.pos, field="channel_extensions")


def _decode(data: bytes, kind: str) -> dict:
    size = len(data)
    code = struct.unpack_from("<I", data)[0] if size >= 4 else None
    obj = dict(constructor=_tag(code) if code is not None else None,
               sha256=hashlib.sha256(data).hexdigest(), unknowns=[])
    reader = None
    try:
        reader = _Decoder(data)
        reader.root = obj
        if kind == "identity":
            reader.identity(obj)
        elif kind == "media" and code not in MESSAGES and code not in SERVICE:
            obj["kind"] = "media"
            obj["media"] = reader.media()
        else:
            reader.message(obj)
        if reader.pos != size:
            raise _Invalid(LAYOUT, reader.pos, field="trailing")
    except _Invalid as exc:
        obj["unknowns"].append({"constructor": obj["constructor"], **exc.issue})
    obj["consumed"] = reader.pos if reader else 0
    obj["unread"] = size - obj["consumed"]
    obj["unread_range"] = [obj["consumed"], size]
    obj["wire_ranges"] = reader.spans if reader else {}
    obj["constructor_counts"] = reader.constructors if reader else {}
    first = next(iter(obj["unknowns"]), {})
    obj["decode_status"] = ("unknown" if first.get("error") == "unknown_constructor" and first.get("offset") == 0
                     else "partial" if obj["unknowns"] else "decoded")
    return obj


def decode_message(data: bytes) -> dict:
    """Decode one Message. Offsets are zero-based within the original data blob."""
    return _decode(data, "message")


def decode_media(data: bytes) -> dict:
    """Accept a complete cached Message or an explicitly tagged MessageMedia."""
    return _decode(data, "media")


def decode_identity(data: bytes) -> dict:
    """Probe supported User, Chat and Channel name prefixes, retaining raw signs."""
    return _decode(data, "identity")
