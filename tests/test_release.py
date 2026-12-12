"""离线验证草稿、附件和标签操作。测试不访问 GitHub。"""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import publish_release as publish
from verify_release import assets, fingerprint, sha256, verify_zip

SHA = "a" * 40
OTHER = "b" * 40
TAG = "v2.0.0"


class Repository(publish.GitHub):
    def __init__(self):
        super().__init__("example/project")
        self.releases = []
        self.ref = None
        self.writes = []
        self.fail_upload = False
        self.fail_readback = False

    def api(self, path, *, method="GET", data=None, pages=False):
        if method == "GET":
            if path == "releases?per_page=100" and pages:
                return deepcopy(self.releases)
            if path == "git/matching-refs/tags/" + TAG and pages:
                return [{"ref": "refs/tags/" + TAG, "object": {"type": "commit", "sha": self.ref}}] if self.ref else []
            if path in ("releases/42", "releases/latest"):
                if self.fail_readback and not self.releases[0]["draft"]:
                    raise ConnectionError("interrupted after publication")
                return deepcopy(self.releases[0])
        self.writes.append((method, path))
        if (method, path) == ("POST", "releases"):
            assert data["draft"] and data["generate_release_notes"] and data["target_commitish"] == SHA
            draft = dict(data, id=42, prerelease=False, html_url="https://example.org/release", assets=[])
            self.releases.insert(0, draft)
            return deepcopy(draft)
        if (method, path) == ("POST", "git/refs"):
            assert self.ref is None and data == {"ref": "refs/tags/" + TAG, "sha": SHA}
            assert len(self.releases[0]["assets"]) == 6
            self.ref = data["sha"]
            return data
        if (method, path) == ("PATCH", "releases/42"):
            assert self.ref == SHA and data == {"draft": False, "make_latest": "true"}
            self.releases[0].update(data, published_at="2026-01-01T00:00:00Z")
            return deepcopy(self.releases[0])
        raise AssertionError((path, method))

    def upload(self, tag, paths):
        assert tag == TAG and self.releases[0]["draft"]
        for path in paths:
            self.writes.append(("upload", path.name))
            data = path.read_bytes()
            self.releases[0]["assets"].append(dict(name=path.name, size=len(data),
                                                   digest="sha256:" + sha256(data), state="uploaded"))
            if self.fail_upload:
                raise ConnectionError("interrupted after one asset")


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(publish, "versions", return_value=("2.0.0", "0.5.0")))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.repo = Repository()
        for name in ("XMemory-2.0.0.zip", "XMemory-2.0.0-skills.zip", "ClientReaders-0.5.0-skills.zip"):
            data = name.encode()
            (self.folder / name).write_bytes(data)
            (self.folder / (name + ".sha256")).write_bytes(f"{sha256(data)}  {name}\n".encode())
        self.files = assets(self.folder, *publish.versions())
        self.bundle = fingerprint(self.files, SHA)

    def execute(self, write=True):
        publish.release(self.repo, self.folder, SHA, self.bundle, publish=write)

    def interrupt(self):
        self.repo.fail_upload = True
        with self.assertRaises(ConnectionError):
            self.execute()
        self.repo.fail_upload = False
        self.assertIsNone(self.repo.ref)
        return self.repo.releases[0]

    def test_dry_run_does_not_write(self):
        self.execute(False)
        self.assertEqual(self.repo.writes, [])
        self.interrupt()
        self.repo.writes.clear()
        self.execute(False)
        self.assertEqual(self.repo.writes, [])

    def test_resume_upload_and_repeat_success(self):
        self.interrupt()
        self.execute()
        self.assertEqual(self.repo.ref, SHA)
        self.assertEqual(len(self.repo.releases), 1)
        self.assertFalse(self.repo.releases[0]["draft"])
        self.assertEqual(self.repo.writes[0], ("POST", "releases"))
        self.assertEqual(self.repo.writes[1:7], [("upload", name) for name in sorted(self.files)])
        self.assertEqual(self.repo.writes[7:], [("POST", "git/refs"), ("PATCH", "releases/42")])
        self.repo.writes.clear()
        self.execute()
        self.assertEqual(self.repo.writes, [])

    def test_interrupted_after_publish_rechecks_existing_release(self):
        self.repo.fail_readback = True
        with self.assertRaises(ConnectionError):
            self.execute()
        self.repo.fail_readback = False
        self.repo.writes.clear()
        self.execute()
        self.assertEqual(self.repo.writes, [])

    def test_resume_after_tag_creation_without_reuploading(self):
        api = self.repo.api
        def fail_before_publish(path, **kwargs):
            if kwargs.get("method") == "PATCH":
                raise ConnectionError("publish request was interrupted")
            return api(path, **kwargs)
        with mock.patch.object(self.repo, "api", side_effect=fail_before_publish), self.assertRaises(ConnectionError):
            self.execute()
        self.assertEqual(self.repo.ref, SHA)
        self.repo.writes.clear()
        self.execute()
        self.assertEqual(self.repo.writes, [("PATCH", "releases/42")])

    def test_newer_release_during_upload_blocks_promotion(self):
        original = self.repo.upload
        def publish_newer(*args):
            original(*args)
            self.repo.releases.append(dict(tag_name="v2.0.1", draft=False, prerelease=False, assets=[]))
        self.repo.upload = publish_newer
        with self.assertRaisesRegex(ValueError, "提升 XMemory"):
            self.execute()
        self.assertIsNone(self.repo.ref)
        self.assertTrue(self.repo.releases[0]["draft"])

    def test_different_tag_cannot_move_even_if_bytes_match(self):
        self.repo.ref = OTHER
        with self.assertRaisesRegex(ValueError, "其他提交"):
            self.execute()
        self.assertFalse(self.repo.writes)
        self.repo.ref = None
        self.execute()
        self.repo.ref = OTHER
        self.repo.writes.clear()
        self.execute(False)
        with self.assertRaisesRegex(ValueError, "另一提交"):
            self.execute()
        self.assertFalse(self.repo.writes)

    def test_changed_draft_or_conflicting_attachment_stops_without_overwrite(self):
        draft = self.interrupt()
        self.repo.writes.clear()
        for fields in ({"target_commitish": OTHER}, {"body": "manual"}, {"prerelease": True}, {"name": "other"}):
            with self.subTest(fields=fields), mock.patch.dict(draft, fields), self.assertRaises(ValueError):
                self.execute()
        for fields in ({"state": "starter"}, {"digest": None}, {"size": 999}, {"name": "unexpected"}):
            with self.subTest(fields=fields), mock.patch.dict(draft["assets"][0], fields), self.assertRaises(ValueError):
                self.execute()
        self.repo.releases.append(deepcopy(draft))
        with self.assertRaisesRegex(ValueError, "多个"):
            self.execute()
        self.assertFalse(self.repo.writes)

    def test_tag_changes_during_upload(self):
        original = self.repo.upload
        def change_tag(*args):
            original(*args)
            self.repo.ref = OTHER
        self.repo.upload = change_tag
        with self.assertRaisesRegex(ValueError, "指向已变化"):
            self.execute()
        self.assertTrue(self.repo.releases[0]["draft"])
        self.assertEqual(self.repo.ref, OTHER)

    def test_existing_assets_must_match_even_on_preview(self):
        self.execute()
        self.repo.writes.clear()
        self.repo.releases[0]["assets"].pop()
        with self.assertRaisesRegex(ValueError, "缺少附件"):
            self.execute(False)
        self.assertFalse(self.repo.writes)

    def test_reader_reuse_requires_same_digest_and_versions_cannot_regress(self):
        name = "ClientReaders-0.5.0-skills.zip"
        item = dict(name=name, **self.files[name])
        previous = dict(tag_name="v1.10.0", draft=False, prerelease=False, assets=[item])
        self.repo.releases.append(previous)
        self.execute(False)
        for fields in ({"digest": "changed"}, {"name": "ClientReaders-0.10.0-skills.zip"}):
            with mock.patch.dict(item, fields), self.assertRaises(ValueError):
                self.execute()
        previous["tag_name"] = "v2.1.0"
        with self.assertRaisesRegex(ValueError, "提升 XMemory"):
            self.execute()
        self.assertFalse(self.repo.writes)

    def test_bundle_is_bound_to_commit_and_every_file(self):
        with self.assertRaises(ValueError):
            publish.release(self.repo, self.folder, OTHER, self.bundle, publish=True)
        name = "XMemory-2.0.0.zip"
        (self.folder / name).write_bytes(b"unverified")
        with self.assertRaisesRegex(ValueError, "外部 SHA256"):
            self.execute()
        (self.folder / (name + ".sha256")).write_bytes(f"{sha256(b'unverified')}  {name}\n".encode())
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            self.execute()
        (self.folder / "extra").touch()
        with self.assertRaisesRegex(ValueError, "恰好"):
            self.execute()
        self.assertFalse(self.repo.writes)

    def test_zip_requires_canonical_payload_and_manifest(self):
        source = self.folder / "input"
        source.write_bytes(b"valid")
        archive = self.folder / "sample.zip"
        for value, key, checksum in [(b"tampered", "input", "unused"), (b"valid", "../input", "unused"),
                                     (b"valid", "input", "wrong")]:
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("sample/" + key, value)
                z.writestr("sample/SHA256SUMS", checksum)
            with self.assertRaises(ValueError):
                verify_zip(archive, {"input": source}, self.folder / "out")
            self.assertFalse((self.folder / "out").exists())

    def test_cli_rejects_publish_outside_manual_main(self):
        with mock.patch.object(sys, "argv", ["release", str(self.folder), "--bundle", self.bundle, "--publish"]), \
             mock.patch.object(publish, "release") as run:
            for event, ref in (("pull_request", "refs/heads/main"), ("workflow_dispatch", "refs/heads/feature")):
                with mock.patch.dict(os.environ, GITHUB_SHA=SHA, GITHUB_ACTIONS="true", GITHUB_REF=ref,
                                     GITHUB_EVENT_NAME=event), self.assertRaises(ValueError):
                    publish.main()
            run.assert_not_called()
