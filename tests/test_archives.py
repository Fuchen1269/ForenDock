import gzip
import io
import json
import stat
import struct
import tarfile
import unittest
import zipfile

from forendock.native.archives import Archive, manifest, network_literals, pool_strings
from forendock.native.configs import config
from forendock.protocol import Fault
from scripts.gen_fixtures import SEALED, apk, server_tar


def zipped(items):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as arc:
        for name, value in items:
            arc.writestr(name, value)
    return buf.getvalue()


class ArchiveTest(unittest.TestCase):
    def test_server(self):
        for sample, kind in [(server_tar(), "tar"), (gzip.compress(server_tar()), "gzip")]:
            data = Archive().scan(io.BytesIO(sample), kind)
            configs = data["configs"]
            self.assertEqual(len(configs), 10)
            self.assertEqual(configs[0]["zone"], "Asia/Shanghai")
            self.assertEqual(configs[1]["ports"], [8080])
            self.assertEqual(configs[2]["hosts"], ["docs.example.test"])
            self.assertEqual(configs[3]["schedules"], ["0 3 * * *"])
            self.assertEqual(configs[4]["verbs"], {"pwd": 1, "ls": 1})
            self.assertEqual(configs[5]["port"], 8888)
            self.assertEqual(configs[7]["networks"], {"backend": "192.0.2.23"})
            self.assertEqual(configs[8]["ports"][0]["host_port"], 8080)
            self.assertEqual(configs[7]["environment"], [{"line": 1, "key": "MODE", "value": "fixture"}])
            self.assertEqual(configs[7]["mounts"], [{"Type": "bind", "Source": "/srv/reports",
                                                    "Destination": "/data", "RW": False}])
            self.assertEqual(configs[3]["entries"][0]["command"], "/opt/run-report")
            self.assertEqual(configs[4]["commands"][0]["epoch"], 1704067200)
            self.assertEqual(configs[4]["commands"][1]["command"], "ls /srv")
            self.assertEqual(configs[9]["file"], "srv/demo/.env.production")
            self.assertEqual([e["value"] for e in configs[9]["environment"]], ['"演示站点"', "8181", "8282"])

    def test_configuration_variants_and_limits(self):
        mounts = config("config.v2.json", b'{"MountPoints":{"/app":{"Source":"/lab/app","RW":false}},'
                        b'"HostConfig":{"Binds":["/srv/demo:/data:ro"]}}')
        self.assertEqual(mounts["mounts"][0]["Destination"], "/app")
        self.assertEqual(mounts["mounts"][1]["Mode"], "ro")
        web = config("nginx.conf", b"server { listen 443 ssl; index index.php index.html; root /srv/demo; }")
        self.assertEqual(web["directives"][1], {"key": "index", "value": "index.php index.html", "line": 1})
        self.assertEqual(config("www/server/panel/data/path.pl", b"/srv/www\n")["site_path"], "/srv/www")
        self.assertEqual(config("var/spool/cron/user", b"@reboot /opt/job\n")["entries"][0]["command"], "/opt/job")
        result = config(".bash_history", b"ls -l\n"*520)
        self.assertTrue(result["partial"])
        self.assertEqual((len(result["commands"]), result["count"]), (512, 520))

    def test_mount_and_schedule_sources(self):
        doc = {"Config": {"Env": ["MODE=one", "MODE=two", "DEBUG=", "malformed"]},
               "HostConfig": {"Binds": [r"D:\Data Folder:C:\reports:ro"]},
               "MountPoints": {"/archive": {"Spec": {"Type": "volume", "Source": "west",
                                                     "Target": "/archive", "ReadOnly": True}}}}
        data = config("config.v2.json", json.dumps(doc).encode())
        self.assertEqual([e["value"] for e in data["environment"]], ["one", "two", ""])
        self.assertEqual(data["unindexed_lines"], [4])
        self.assertEqual(data["mounts"][0]["Target"], "/archive")
        self.assertEqual(data["mounts"][1], {"Type": "bind", "Source": r"D:\Data Folder",
                                              "Destination": r"C:\reports", "Mode": "ro"})
        task = "  05\t08  * * 1-5  analyst  /opt/report  --daily   "
        item, = config("etc/cron.d/reports", task.encode())["entries"]
        self.assertEqual((item["user"], item["source_line"], item["command"]),
                         ("analyst", task, "/opt/report  --daily   "))
        line, = config(".bash_history", b"#1704067200\n  df -h  \n")["commands"]
        self.assertEqual((line["timestamp_line"], line["timestamp_text"], line["line"], line["command"]),
                         (1, "#1704067200", 2, "  df -h  "))

    def test_metadata_only(self):
        self.assertEqual(config("config.v2.json", b'{"Config":{"Env":["OTHER=HIDDEN"]}}')["environment"],
                         [{"line": 1, "key": "OTHER", "value": "HIDDEN"}])
        self.assertEqual([c["command"] for c in config(".bash_history", b"echo HIDDEN\nunknown HIDDEN")["commands"]],
                         ["echo HIDDEN", "unknown HIDDEN"])
        self.assertEqual(config("etc/crontab", b"0 * * * * user echo HIDDEN")["entries"][0]["command"], "echo HIDDEN")
        docs = [config("www/server/panel/data/domain.conf", b"example.com?x=HIDDEN"),
                network_literals(b"https://example.test/path?s=HIDDEN\0 203.0.113.12\x00")]
        self.assertNotIn("HIDDEN", json.dumps(docs))
        self.assertIsNone(config("etc/shadow", b"unused"))
        self.assertEqual(Archive().scan(io.BytesIO(SEALED), "zip")["encrypted"], 1)

    def test_nested_skips_links_and_limits(self):
        link = zipfile.ZipInfo("etc/timezone")
        link.external_attr = stat.S_IFLNK << 16
        data = zipped([("../etc/timezone", "Asia/Tokyo"), ("/a", "ignored"),
                       (link, "../../etc/timezone"), ("folder/child.zip", SEALED),
                       ("huge", bytes(300000)), ("client.apk", apk())])
        info = Archive().scan(io.BytesIO(data), "zip")
        self.assertEqual(info["configs"], [])
        self.assertEqual(info["skipped"], 4)
        self.assertEqual(info["encrypted"], 1)
        self.assertEqual(info["apk"]["manifest"]["package"], "test.example.ledger")
        self.assertEqual(info["apk"]["binaries"][0]["hosts"], ["billing.example.test"])
        self.assertEqual(info["apk"]["binaries"][1]["addresses"], ["192.0.2.12"])
        with self.assertRaises(Fault):
            Archive().scan(io.BytesIO(data[:-5]), "zip")
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as archive:
            entry = tarfile.TarInfo("etc/timezone")
            entry.type = tarfile.SYMTYPE
            entry.linkname = "/tmp/no"
            archive.addfile(entry)
        self.assertEqual(Archive().scan(io.BytesIO(buf.getvalue()), "tar")["skipped"], 1)

    def test_axml(self):
        body = b"\x08\x08manifest\0\x07\x07package\0\x08\x08org.demo\0"
        pool = struct.pack("<HH9I", 1, 28, 40+len(body), 3, 0, 256, 40, 0, 0, 11, 21) + body
        self.assertEqual(pool_strings(pool), ["manifest", "package", "org.demo"])
        node = (struct.pack("<HHIII", 258, 16, 56, 0, 0)
                + struct.pack("<II6H", 0, 0, 20, 20, 1, 0, 0, 0)
                + struct.pack("<IIIHBBI", 0, 1, 2, 8, 0, 3, 2))
        sample = struct.pack("<HHI", 3, 8, 8+len(pool)+len(node)) + pool + node
        self.assertEqual(manifest(sample)["package"], "org.demo")
        with self.assertRaises(Fault):
            manifest(sample[:-2])
