#!/usr/bin/env python3
"""通过 gh 预检或发布已验收的 XMemory 附件。默认只读。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from verify_release import assets, fingerprint, require, versions


class GitHub:
    def __init__(self, repo):
        self.repo = repo

    def api(self, path, *, method="GET", data=None, pages=False):
        command = ["gh", "api", f"repos/{self.repo}/{path}", "--method", method]
        if pages:
            command += ["--paginate", "--slurp"]
        if data is not None:
            command += ["--input", "-"]
        result = subprocess.run(command, input=json.dumps(data) if data is not None else None,
                                stdout=subprocess.PIPE, encoding="utf-8", check=True)
        value = json.loads(result.stdout)
        return [item for page in value for item in page] if pages else value

    def tag_commit(self, tag):
        # matching-refs 返回空数组表示不存在。权限、网络等查询错误不能当作标签不存在。
        refs = self.api(f"git/matching-refs/tags/{tag}", pages=True)
        for ref in refs:
            if ref["ref"] == f"refs/tags/{tag}":
                obj = ref["object"]
                if obj["type"] == "tag":
                    obj = self.api("git/tags/" + obj["sha"])["object"]
                require(obj["type"] == "commit", f"标签 {tag} 没有直接指向提交")
                return obj["sha"]
        return None

    def upload(self, tag, paths):
        # gh 默认拒绝覆盖已存在的同名附件。
        subprocess.run(["gh", "release", "upload", tag, "--repo", self.repo, *paths], check=True)


def missing_assets(release, expected):
    remaining = set(expected)
    for asset in release["assets"]:
        name = asset["name"]
        require(name in remaining, f"存在额外或重复附件 {name}，请核对草稿")
        require(asset["state"] == "uploaded" and all(asset.get(k) == v for k, v in expected[name].items()),
                f"附件 {name} 的上传状态、大小或摘要不一致，请核对原文件")
        remaining.remove(name)
    return sorted(remaining)


def number(version):
    return tuple(map(int, version.split(".")))


def check_history(releases, xmemory, readers, files):
    for release in releases:
        if release["draft"] or release["prerelease"]:
            continue
        tag = release["tag_name"]
        if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
            require(number(tag[1:]) < number(xmemory), f"已有正式版 {tag}，请提升 XMemory 版本")
        for item in release["assets"]:
            match = re.fullmatch(r"ClientReaders-([0-9]+\.[0-9]+\.[0-9]+)-skills\.zip", item["name"])
            if match:
                require(number(match[1]) <= number(readers), f"读取器版本低于 {tag} 已发布的版本")
                if number(match[1]) == number(readers):
                    require(item["name"] in files and item.get("digest") == files[item["name"]]["digest"],
                            f"读取器 {readers} 与 {tag} 的同名包内容不同，请提升读取器版本")


def release(github, directory, commit, bundle, *, publish=False):
    xmemory, readers = versions()
    tag = f"v{xmemory}"
    title = f"XMemory {xmemory} / Client Readers {readers}"
    files = assets(directory, xmemory, readers)
    require(fingerprint(files, commit) == bundle, "附件与验证任务的提交或摘要不符，请重新运行完整工作流")
    releases = github.api("releases?per_page=100", pages=True)
    matches = [r for r in releases if r["tag_name"] == tag]
    require(len(matches) <= 1, f"找到多个 {tag} 草稿或发行记录，请先核对")
    existing = matches[0] if matches else None
    target = github.tag_commit(tag)
    print(f"{title}，本次提交 {commit}，已核对 {len(files)} 份附件")
    if existing and not existing["draft"]:
        require(not existing["prerelease"] and existing["published_at"] and target, f"请核对 {tag} 的标签和预发行状态")
        require(not missing_assets(existing, files), f"已发布的 {tag} 缺少附件，禁止覆盖")
        if target != commit:
            require(not publish, f"{tag} 已指向另一提交 {target}，请更新版本号")
            print(f"演练完成，六份附件与已发布的 {tag} 一致。标签指向 {target}，新提交需要新版本号。")
        latest = github.api("releases/latest")
        if latest["id"] != existing["id"]:
            require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", latest["tag_name"]) and
                    number(latest["tag_name"][1:]) > number(xmemory), f"请核对 {tag} 的 Latest 状态")
        print("保留已有正式版", existing["html_url"])
        return

    check_history(releases, xmemory, readers, files)
    require(target in (None, commit), f"{tag} 已指向其他提交，禁止移动标签")
    marker = f"<!-- xmemory-release {commit} {bundle} -->"
    body = (f"{marker}\n{title}\n\n"
            f"[安装与升级](https://github.com/{github.repo}/blob/{tag}/docs/release-install.md) · "
            f"[验证记录](https://github.com/{github.repo}/blob/{tag}/docs/validation.md)\n\n"
            "每个 ZIP 附同名 .zip.sha256 校验文件，包内附 SHA256SUMS。\n\n")

    def check_draft(draft):
        require(draft["draft"] and not draft["prerelease"] and draft["tag_name"] == tag and
                draft["target_commitish"] == commit and draft["name"] == title and
                (draft["body"] or "").startswith(marker), "草稿来源或目标提交不一致，请核对后重试")
        return missing_assets(draft, files)

    missing = check_draft(existing) if existing else sorted(files)
    if not publish:
        print(f"只读演练通过，待上传 {len(missing)} 份附件。未创建标签或 Release。")
        return

    if not existing:
        existing = github.api("releases", method="POST", data={
            "tag_name": tag, "target_commitish": commit, "name": title, "draft": True,
            "body": body, "generate_release_notes": True,
        })
    # 草稿链接可能是 untagged-...。后续核对和发布均使用确定的 Release ID。
    endpoint = f"releases/{existing['id']}"
    print(f"核验 {tag} 草稿 ID {existing['id']}", flush=True)
    missing = check_draft(github.api(endpoint))
    if missing:
        github.upload(tag, [directory / name for name in missing])
    require(not check_draft(github.api(endpoint)), "上传未完成，保留草稿，请重新运行发布任务")
    # 上传期间若有其他渠道发布了更新的版本，不能再把旧版设成 Latest。
    check_history(github.api("releases?per_page=100", pages=True), xmemory, readers, files)
    target = github.tag_commit(tag)
    if target is None:
        github.api("git/refs", method="POST", data={"ref": f"refs/tags/{tag}", "sha": commit})
    require(github.tag_commit(tag) == commit, f"{tag} 指向已变化，保留草稿")
    require(not check_draft(github.api(endpoint)), "草稿附件已变化，请重新核对")
    github.api(endpoint, method="PATCH", data={"draft": False, "make_latest": "true"})
    final = github.api(endpoint)
    require(not final["draft"] and not final["prerelease"] and final["tag_name"] == tag and
            final["name"] == title and final["published_at"] and not missing_assets(final, files) and
            github.tag_commit(tag) == commit and github.api("releases/latest")["id"] == final["id"],
            "发布后的标签、附件或 Latest 状态异常，请核对远端")
    print("正式版发布成功", final["html_url"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--bundle", required=True, help="同一次只读构建任务输出的摘要")
    parser.add_argument("--publish", action="store_true", help="通过 main 的手动 Release 工作流正式发布")
    args = parser.parse_args()
    commit = os.environ["GITHUB_SHA"]
    if args.publish:
        require(os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and
                os.environ.get("GITHUB_REF") == "refs/heads/main" and
                os.environ.get("GITHUB_ACTIONS") == "true", "只能从 main 手动发起正式发布")
    require(re.fullmatch("[0-9a-f]{40}", commit), "需要完整提交 SHA")
    release(GitHub(os.environ["GITHUB_REPOSITORY"]), args.directory, commit, args.bundle, publish=args.publish)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
