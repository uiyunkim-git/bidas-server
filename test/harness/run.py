"""Does the access manager actually grant what its screens say?

Every case sets permissions the way an operator would -- by posting the real
form to the real app -- and then checks what mc, rclone and boto3 are allowed
to do with them. Nothing here reads the policy module: if the generated policy
and the grid ever disagree, these tests are what notices.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field

import boto3
import requests
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

MANAGE = os.environ.get("MANAGE_URL", "http://proxy/manage")
MANAGE_PATH = MANAGE[len(re.match(r"https?://[^/]+", MANAGE).group(0)):]
S3 = os.environ.get("S3_URL", "http://minio:9000")
ADMIN_USER = os.environ["MINIO_ROOT_USER"]
ADMIN_PASS = os.environ["MINIO_ROOT_PASSWORD"]
PW = "test-password-123456"

NEURO = "neuropathology-consortium"
ARRAY = "array-collection"

RED, GREEN, GREY, OFF = "\033[31m", "\033[32m", "\033[90m", "\033[0m"


# ── driving the web app ──────────────────────────────────────────────────
class Manager:
    def __init__(self) -> None:
        self.http = requests.Session()
        r = self.http.post(
            f"{MANAGE}/login",
            data={"access_key": ADMIN_USER, "secret_key": ADMIN_PASS},
            allow_redirects=False,
            timeout=30,
        )
        assert r.status_code == 303, f"login failed: {r.status_code} {r.text[:300]}"

    def csrf(self, kind: str, name: str) -> str:
        html = self.http.get(f"{MANAGE}/people/{kind}/{name}", timeout=30).text
        m = re.search(r'name="csrf" value="([^"]+)"', html)
        assert m, "no csrf token on the page"
        return m.group(1)

    def rows(self, kind: str, name: str, bucket: str, prefix: str = "") -> dict[str, str]:
        """{path: form field name} for one level of folders, from the app itself."""
        html = self.http.get(
            f"{MANAGE}/tree/{kind}/{name}",
            params={"bucket": bucket, "prefix": prefix},
            timeout=30,
        ).text
        out = {}
        for block in re.split(r"(?=<tr )", html):
            path = re.search(r'data-path="([^"]*)"', block)
            if not path:
                continue
            bucket_, _, prefix_ = path.group(1).partition("/")
            raw = json.dumps([bucket_, prefix_], ensure_ascii=False).encode()
            derived = "g:" + base64.urlsafe_b64encode(raw).decode().rstrip("=")
            # A row whose ancestor already grants write carries no control at
            # all -- there is nothing left to raise it to -- so the name is
            # derived from the path. Where the app does render a control, its
            # name must agree, which is the encoding cross-check this started
            # out as.
            fld = re.search(r'name="(g:[^"]+)"', block)
            if fld:
                assert fld.group(1) == derived, (
                    f"{path.group(1)}: app calls this {fld.group(1)}, "
                    f"the path encodes to {derived}"
                )
            out[path.group(1)] = derived
        return out

    def field_for(self, kind: str, name: str, bucket: str, prefix: str) -> str:
        """Ask the app what it calls this row, rather than guessing."""
        if prefix == "":
            raw = json.dumps([bucket, ""], ensure_ascii=False).encode()
            return "g:" + base64.urlsafe_b64encode(raw).decode().rstrip("=")
        parent = "/".join(prefix.rstrip("/").split("/")[:-1])
        parent = parent + "/" if parent else ""
        rows = self.rows(kind, name, bucket, parent)
        key = f"{bucket}/{prefix}"
        assert key in rows, f"{key} not offered by the app (saw {sorted(rows)})"
        return rows[key]

    def files_csrf(self, bucket: str, prefix: str = "") -> str:
        html = self.http.get(f"{MANAGE}/files/{bucket}", params={"prefix": prefix},
                             timeout=30).text
        m = re.search(r'name="csrf" value="([^"]+)"', html)
        assert m, "no csrf token on the browse page"
        return m.group(1)

    def listing(self, bucket: str, prefix: str = "") -> str:
        return self.http.get(f"{MANAGE}/files/{bucket}", params={"prefix": prefix},
                             timeout=30).text

    def has_row(self, bucket: str, prefix: str, target: str) -> bool:
        """Is there really a row for this key? The flash echoes names back,
        so a plain substring search would see a file it had just deleted."""
        return f'data-delete="{target}"' in self.listing(bucket, prefix)

    def file_post(self, bucket: str, action: str, prefix: str, **fields):
        data = {"csrf": self.files_csrf(bucket, prefix), "prefix": prefix, **fields}
        return self.http.post(f"{MANAGE}/files/{bucket}/{action}", data=data,
                              allow_redirects=False, timeout=120)

    def set_grants(
        self,
        kind: str,
        name: str,
        grants: dict[tuple[str, str], str],
        browse: set[str] | None = None,
    ) -> None:
        data = [("csrf", self.csrf(kind, name))]
        for (bucket, prefix), level in grants.items():
            data.append((self.field_for(kind, name, bucket, prefix), level))
        for bucket in browse or set():
            data.append(("b:" + base64.urlsafe_b64encode(bucket.encode()).decode().rstrip("="), "1"))
        r = self.http.post(
            f"{MANAGE}/people/{kind}/{name}/access",
            data=data,
            allow_redirects=False,
            timeout=60,
        )
        assert r.status_code == 303, f"save failed: {r.status_code} {r.text[:400]}"

    def preview(self, kind: str, name: str, grants: dict[tuple[str, str], str]) -> str:
        data = [("csrf", self.csrf(kind, name))]
        for (bucket, prefix), level in grants.items():
            data.append((self.field_for(kind, name, bucket, prefix), level))
        return self.http.post(
            f"{MANAGE}/people/{kind}/{name}/preview", data=data, timeout=60
        ).text

    def new_user(self, name: str, password: str = PW) -> None:
        html = self.http.get(f"{MANAGE}/people/new", timeout=30).text
        token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        self.http.post(
            f"{MANAGE}/people/new",
            data={"csrf": token, "kind": "user", "name": name, "password": password},
            timeout=30,
        )

    def new_group(self, name: str, members: list[str]) -> None:
        html = self.http.get(f"{MANAGE}/people/new?kind=group", timeout=30).text
        token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        self.http.post(
            f"{MANAGE}/people/new",
            data=[("csrf", token), ("kind", "group"), ("name", name)]
            + [("members", m) for m in members],
            timeout=30,
        )

    def new_key(self, user: str, label: str) -> tuple[str, str]:
        html = self.http.post(
            f"{MANAGE}/people/user/{user}/keys",
            data={"csrf": self.csrf("user", user), "label": label},
            timeout=30,
        ).text
        codes = re.findall(r"<code>([^<]+)</code>", html)
        return codes[0].strip(), codes[1].strip()

    def set_status(self, user: str, enable: bool) -> None:
        self.http.post(
            f"{MANAGE}/people/user/{user}/status",
            data={"csrf": self.csrf("user", user), "enable": "1" if enable else "0"},
            timeout=30,
        )

    def reach(self, kind: str, name: str) -> str:
        return self.http.get(f"{MANAGE}/people/{kind}/{name}?tab=reach", timeout=30).text


# ── the three clients ────────────────────────────────────────────────────
@dataclass
class Who:
    access_key: str
    secret_key: str


def _run(cmd: list[str], env_extra: dict | None = None) -> bool:
    env = {**os.environ, **(env_extra or {})}
    p = subprocess.run(cmd, capture_output=True, env=env, timeout=120)
    return p.returncode == 0


class Mc:
    name = "mc"

    def __init__(self, who: Who) -> None:
        self.cfg = f"/tmp/mc-{who.access_key}"
        self.who = who
        # `alias set` checks the credentials, so a locked account cannot even
        # register one. That is a refusal, not a harness failure.
        self.registered = subprocess.run(
            ["mc", "--config-dir", self.cfg, "alias", "set", "t", S3,
             who.access_key, who.secret_key],
            capture_output=True, timeout=60,
        ).returncode == 0

    def _mc(self, *args: str) -> bool:
        if not self.registered:
            return False
        return _run(["mc", "--config-dir", self.cfg, *args])

    def list_buckets(self) -> set[str]:
        if not self.registered:
            return set()
        p = subprocess.run(
            ["mc", "--config-dir", self.cfg, "ls", "--json", "t"],
            capture_output=True, text=True, timeout=60,
        )
        out = set()
        for line in p.stdout.splitlines():
            try:
                out.add(json.loads(line)["key"].rstrip("/"))
            except Exception:
                pass
        return out

    def list_root(self, b): return self._mc("ls", f"t/{b}")
    def list_folder(self, b, p): return self._mc("ls", f"t/{b}/{p}")
    def list_recursive(self, b, p): return self._mc("ls", "--recursive", f"t/{b}/{p}")
    def get(self, b, k): return self._mc("cat", f"t/{b}/{k}")
    def put(self, b, k): return self._mc("cp", "--quiet", "/tmp/payload", f"t/{b}/{k}")
    def delete(self, b, k): return self._mc("rm", f"t/{b}/{k}")
    def big_put(self, b, k): return self._mc("cp", "--quiet", "/tmp/big", f"t/{b}/{k}")


class Rclone:
    name = "rclone"

    def __init__(self, who: Who) -> None:
        # Defined through the environment rather than a connection string:
        # rclone splits a connection string on ":", which mangles an endpoint
        # like http://minio:9000.
        self.remote = "t:"
        self.env = {
            "RCLONE_CONFIG_T_TYPE": "s3",
            "RCLONE_CONFIG_T_PROVIDER": "Minio",
            "RCLONE_CONFIG_T_ENV_AUTH": "false",
            "RCLONE_CONFIG_T_ACCESS_KEY_ID": who.access_key,
            "RCLONE_CONFIG_T_SECRET_ACCESS_KEY": who.secret_key,
            "RCLONE_CONFIG_T_ENDPOINT": S3,
            "RCLONE_CONFIG_T_REGION": "us-east-1",
            # What /upload.html already tells contributors to set. Without it
            # rclone calls CreateBucket before every upload and is refused,
            # because a folder grant deliberately carries no s3:CreateBucket.
            "RCLONE_CONFIG_T_NO_CHECK_BUCKET": "true",
        }

    def env_without_no_check_bucket(self) -> dict:
        return {k: v for k, v in self.env.items() if "NO_CHECK_BUCKET" not in k}

    def put_naive(self, b, k) -> bool:
        """rclone as somebody would configure it straight from rclone.org."""
        return _run(
            ["rclone", "--low-level-retries", "1", "--retries", "1",
             "copyto", "/tmp/payload", f"{self.remote}{b}/{k}"],
            self.env_without_no_check_bucket(),
        )

    def _rc(self, *args: str) -> bool:
        return _run(
            ["rclone", "--low-level-retries", "1", "--retries", "1", *args], self.env
        )

    def list_buckets(self) -> set[str]:
        p = subprocess.run(
            ["rclone", "--low-level-retries", "1", "--retries", "1", "lsf", self.remote],
            capture_output=True, text=True, timeout=120, env={**os.environ, **self.env},
        )
        return {l.rstrip("/") for l in p.stdout.split() if l.strip()}

    def list_root(self, b): return self._rc("lsf", f"{self.remote}{b}")
    def list_folder(self, b, p): return self._rc("lsf", f"{self.remote}{b}/{p}")
    def list_recursive(self, b, p): return self._rc("lsf", "-R", f"{self.remote}{b}/{p}")
    def get(self, b, k): return self._rc("cat", f"{self.remote}{b}/{k}")
    def put(self, b, k): return self._rc("copyto", "/tmp/payload", f"{self.remote}{b}/{k}")
    def delete(self, b, k): return self._rc("deletefile", f"{self.remote}{b}/{k}")
    def big_put(self, b, k): return self._rc("copyto", "/tmp/big", f"{self.remote}{b}/{k}")


class Boto:
    name = "boto3"

    def __init__(self, who: Who) -> None:
        self.c = boto3.client(
            "s3",
            endpoint_url=S3,
            aws_access_key_id=who.access_key,
            aws_secret_access_key=who.secret_key,
            region_name="us-east-1",
            config=Config(signature_version="s3v4", retries={"max_attempts": 1}),
        )

    @staticmethod
    def _ok(fn) -> bool:
        try:
            fn()
            return True
        except (ClientError, BotoCoreError):
            return False

    def list_buckets(self) -> set[str]:
        try:
            return {b["Name"] for b in self.c.list_buckets()["Buckets"]}
        except (ClientError, BotoCoreError):
            return set()

    def _list(self, b, prefix, delimiter):
        return lambda: self.c.list_objects_v2(
            Bucket=b, Prefix=prefix, Delimiter=delimiter, MaxKeys=5
        )

    def list_root(self, b): return self._ok(self._list(b, "", "/"))
    def list_folder(self, b, p): return self._ok(self._list(b, p, "/"))
    def list_recursive(self, b, p): return self._ok(self._list(b, p, ""))
    def get(self, b, k): return self._ok(lambda: self.c.get_object(Bucket=b, Key=k)["Body"].read())
    def put(self, b, k): return self._ok(lambda: self.c.put_object(Bucket=b, Key=k, Body=b"x"))
    def delete(self, b, k): return self._ok(lambda: self.c.delete_object(Bucket=b, Key=k))

    def big_put(self, b, k):
        def go():
            with open("/tmp/big", "rb") as fh:
                self.c.upload_fileobj(fh, b, k)
        return self._ok(go)


# ── the cases ────────────────────────────────────────────────────────────
@dataclass
class Case:
    name: str
    grants: dict
    browse: set = field(default_factory=set)
    expect: dict = field(default_factory=dict)
    buckets: set | None = None
    note: str = ""


SAMPLE = "Hippocampus/sample_001.fastq.gz"
OTHER = "Cerebellum/sample_001.fastq.gz"

CASES = [
    Case(
        "권한 없음",
        grants={},
        expect={
            ("list_root", NEURO): False,
            ("list_folder", NEURO, "Hippocampus/"): False,
            ("get", NEURO, SAMPLE): False,
            ("put", NEURO, "Hippocampus/x.txt"): False,
        },
        buckets=set(),
        note="아무 버킷도 보이지 않아야 한다",
    ),
    Case(
        "폴더 하나 읽기",
        grants={(NEURO, "Hippocampus/"): "read"},
        expect={
            ("list_folder", NEURO, "Hippocampus/"): True,
            ("list_recursive", NEURO, "Hippocampus/"): True,
            ("get", NEURO, SAMPLE): True,
            ("put", NEURO, "Hippocampus/x.txt"): False,
            ("delete", NEURO, SAMPLE): False,
            ("list_folder", NEURO, "Cerebellum/"): False,
            ("get", NEURO, OTHER): False,
            ("list_root", NEURO): False,
            ("list_recursive", NEURO, ""): False,
        },
        buckets={NEURO},
        note="버킷 전체 목록은 막히고 다른 버킷은 이름도 안 보인다",
    ),
    Case(
        "폴더 하나 읽기+쓰기",
        grants={(NEURO, "Hippocampus/"): "write"},
        expect={
            ("get", NEURO, SAMPLE): True,
            ("put", NEURO, "Hippocampus/written.txt"): True,
            ("delete", NEURO, "Hippocampus/written.txt"): True,
            ("big_put", NEURO, "Hippocampus/big.bin"): True,
            ("put", NEURO, "Cerebellum/written.txt"): False,
            ("list_root", NEURO): False,
        },
        buckets={NEURO},
        note="멀티파트 업로드 포함",
    ),
    Case(
        "하위 폴더만 읽기",
        grants={(NEURO, "Hippocampus/batch2/"): "read"},
        expect={
            ("list_folder", NEURO, "Hippocampus/batch2/"): True,
            ("get", NEURO, "Hippocampus/batch2/sample_003.fastq.gz"): True,
            ("list_folder", NEURO, "Hippocampus/"): False,
            ("get", NEURO, SAMPLE): False,
        },
        buckets={NEURO},
        note="상위 폴더는 열리지 않는다",
    ),
    Case(
        "이름이 겹치는 이웃 폴더",
        grants={(ARRAY, "Prefrontal_Cortex/"): "read"},
        expect={
            ("list_folder", ARRAY, "Prefrontal_Cortex/"): True,
            ("get", ARRAY, "Prefrontal_Cortex/sample_001.fastq.gz"): True,
            ("list_folder", ARRAY, "Prefrontal_Cortex_Exome_Sequencing/"): False,
            ("get", ARRAY, "Prefrontal_Cortex_Exome_Sequencing/sample_001.fastq.gz"): False,
        },
        buckets={ARRAY},
        note="Prefrontal_Cortex/ 권한이 Prefrontal_Cortex_Exome_Sequencing/ 로 새지 않는다",
    ),
    Case(
        "버킷 전체 읽기",
        grants={(NEURO, ""): "read"},
        expect={
            ("list_root", NEURO): True,
            ("list_recursive", NEURO, ""): True,
            ("get", NEURO, SAMPLE): True,
            ("get", NEURO, OTHER): True,
            ("put", NEURO, "Hippocampus/x.txt"): False,
            ("list_root", ARRAY): False,
        },
        buckets={NEURO},
    ),
    Case(
        "버킷 전체 읽기+쓰기",
        grants={(NEURO, ""): "write"},
        expect={
            ("put", NEURO, "Cerebellum/anywhere.txt"): True,
            ("delete", NEURO, "Cerebellum/anywhere.txt"): True,
            ("list_root", NEURO): True,
        },
        buckets={NEURO},
    ),
    Case(
        "두 버킷, 서로 다른 권한",
        grants={(NEURO, "Hippocampus/"): "write", (ARRAY, "STG/"): "read"},
        expect={
            ("put", NEURO, "Hippocampus/two.txt"): True,
            ("delete", NEURO, "Hippocampus/two.txt"): True,
            ("get", ARRAY, "STG/sample_001.fastq.gz"): True,
            ("put", ARRAY, "STG/two.txt"): False,
        },
        buckets={NEURO, ARRAY},
    ),
    Case(
        "폴더 이름 공개 켜기",
        grants={(NEURO, "Hippocampus/"): "read"},
        browse={NEURO},
        expect={
            ("list_root", NEURO): True,
            ("list_folder", NEURO, "Cerebellum/"): True,   # 이름은 보이고
            ("get", NEURO, OTHER): False,                   # 내용은 못 연다
            ("get", NEURO, SAMPLE): True,
            ("put", NEURO, "Cerebellum/x.txt"): False,
        },
        buckets={NEURO},
        note="켜면 파일 이름은 전부 보인다 - 화면에 그렇게 적혀 있다",
    ),
]


# ── running them ─────────────────────────────────────────────────────────
def check(client, op: tuple, want: bool) -> tuple[bool, str]:
    kind = op[0]
    got = getattr(client, kind)(*op[1:])
    return got == want, f"{kind}({', '.join(op[1:])}) -> {'허용' if got else '거부'}"


def main() -> int:
    subprocess.run(["sh", "-c", "head -c 1000 /dev/urandom > /tmp/payload"], check=True)
    subprocess.run(
        ["sh", "-c", "head -c 120000000 /dev/urandom > /tmp/big"], check=True
    )

    mgr = Manager()
    user = "perm-test-user"
    mgr.new_user(user)
    mgr.set_status(user, True)

    failures: list[str] = []
    checks = 0

    for case in CASES:
        print(f"\n{case.name}" + (f"  {GREY}— {case.note}{OFF}" if case.note else ""))
        mgr.set_grants("user", user, case.grants, case.browse)
        time.sleep(0.4)  # MinIO applies a policy change asynchronously
        who = Who(user, PW)
        for client in (Mc(who), Rclone(who), Boto(who)):
            if case.buckets is not None:
                seen = client.list_buckets()
                checks += 1
                if seen != case.buckets:
                    failures.append(
                        f"{case.name} / {client.name}: 보이는 버킷 {sorted(seen)} "
                        f"!= 기대 {sorted(case.buckets)}"
                    )
                    print(f"  {RED}✗{OFF} {client.name:7} 보이는 버킷 {sorted(seen)}")
                else:
                    print(f"  {GREEN}✓{OFF} {client.name:7} 보이는 버킷 {sorted(seen) or '없음'}")
            for op, want in case.expect.items():
                checks += 1
                ok, desc = check(client, op, want)
                if ok:
                    print(f"  {GREEN}✓{OFF} {client.name:7} {desc}")
                else:
                    failures.append(f"{case.name} / {client.name}: {desc} (기대와 다름)")
                    print(f"  {RED}✗{OFF} {client.name:7} {desc}  ← 기대: "
                          f"{'허용' if want else '거부'}")

    # ── things that are not a grant matrix ───────────────────────────────
    print(f"\n접근 키는 그 사람의 권한만 갖는다")
    mgr.set_grants("user", user, {(NEURO, "Hippocampus/"): "read"})
    ak, sk = mgr.new_key(user, "harness")
    time.sleep(0.4)
    key_client = Mc(Who(ak, sk))
    for op, want in {
        ("get", NEURO, SAMPLE): True,
        ("get", NEURO, OTHER): False,
        ("put", NEURO, "Hippocampus/key.txt"): False,
    }.items():
        checks += 1
        ok, desc = check(key_client, op, want)
        print(f"  {GREEN + '✓' + OFF if ok else RED + '✗' + OFF} mc      {desc}")
        if not ok:
            failures.append(f"접근 키 / mc: {desc}")

    print(f"\n그룹 권한이 구성원에게 더해진다")
    member = "perm-test-member"
    mgr.new_user(member)
    mgr.new_group("perm-test-group", [member])
    mgr.set_grants("group", "perm-test-group", {(ARRAY, "STG/"): "read"})
    mgr.set_grants("user", member, {(NEURO, "Hippocampus/"): "read"})
    time.sleep(0.6)
    mc_member = Mc(Who(member, PW))
    for op, want in {
        ("get", ARRAY, "STG/sample_001.fastq.gz"): True,   # 그룹에서
        ("get", NEURO, SAMPLE): True,                       # 본인에게서
        ("get", NEURO, OTHER): False,
    }.items():
        checks += 1
        ok, desc = check(mc_member, op, want)
        print(f"  {GREEN + '✓' + OFF if ok else RED + '✗' + OFF} mc      {desc}")
        if not ok:
            failures.append(f"그룹 / mc: {desc}")
    checks += 1
    seen = mc_member.list_buckets()
    if seen == {NEURO, ARRAY}:
        print(f"  {GREEN}✓{OFF} mc      보이는 버킷 {sorted(seen)}")
    else:
        failures.append(f"그룹 / mc: 보이는 버킷 {sorted(seen)}")
        print(f"  {RED}✗{OFF} mc      보이는 버킷 {sorted(seen)}")

    print(f"\n잠근 계정은 아무것도 못 한다")
    mgr.set_status(member, False)
    time.sleep(0.4)
    for client in (Mc(Who(member, PW)), Boto(Who(member, PW))):
        checks += 1
        ok, desc = check(client, ("get", NEURO, SAMPLE), False)
        print(f"  {GREEN + '✓' + OFF if ok else RED + '✗' + OFF} {client.name:7} {desc}")
        if not ok:
            failures.append(f"잠근 계정 / {client.name}: {desc}")
    mgr.set_status(member, True)

    print(f"\n사용자가 자기 비밀번호를 바꾼다 — 관리자 로그인 없이")
    anon = requests.Session()   # no admin cookie: an ordinary person

    def change(name, cur, new, new2=None):
        return anon.post(f"{MANAGE}/password", data={
            "user": name, "current_password": cur,
            "new_password": new, "new_password2": new if new2 is None else new2,
        }, timeout=30).text

    new_pw = "changed-by-self-98765"
    bare = "perm-test-bare"
    mgr.new_user(bare)
    mgr.set_status(bare, True)
    page_ok = anon.get(f"{MANAGE}/password", timeout=30)
    results = [
        ("로그인 없이 페이지가 열린다",
         page_ok.status_code == 200 and 'name="current_password"' in page_ok.text),
        ("지금 비밀번호가 틀리면 거절",
         "맞지 않습니다" in change(member, "wrong-password-000", new_pw)),
        ("새 비밀번호 두 칸이 다르면 거절",
         "서로 다릅니다" in change(member, PW, new_pw, new_pw + "x")),
        ("너무 짧으면 거절", "자여야 합니다" in change(member, PW, "short")),
        ("거절된 뒤에도 원래 비밀번호는 그대로", Mc(Who(member, PW)).get(NEURO, SAMPLE)),
        ("발급받은 접근 키로는 계정 비밀번호를 못 바꾼다",
         "접근 키로는 바꿀 수 없습니다" in change(ak, sk, new_pw) and Mc(Who(ak, sk)).get(NEURO, SAMPLE)),
        ("권한이 하나도 없는 계정은 MinIO가 막고, 그렇게 알려 준다",
         "권한이 하나도 없어서" in change(bare, PW, new_pw)),
        ("맞게 넣으면 바뀐다", "비밀번호를 바꿨습니다" in change(member, PW, new_pw)),
    ]
    time.sleep(0.4)
    after = Mc(Who(member, new_pw))
    results += [
        ("새 비밀번호로 된다 — 본인 권한 유지", after.get(NEURO, SAMPLE)),
        ("그룹에서 받은 권한도 유지", after.get(ARRAY, "STG/sample_001.fastq.gz")),
        ("권한이 늘지 않는다", not after.get(NEURO, OTHER)),
        ("예전 비밀번호는 더 이상 안 된다", not Mc(Who(member, PW)).get(NEURO, SAMPLE)),
    ]
    #  Five wrong guesses close the page to that name, even for the right one.
    for _ in range(5):
        change(user, "wrong-password-000", new_pw)
    results.append(("다섯 번 틀리면 잠시 막힌다",
                    "잠시 막아 두었습니다" in change(user, PW, new_pw)))
    results.append(("막힌 동안 비밀번호는 그대로", NEURO in Mc(Who(user, PW)).list_buckets()))
    for desc, ok in results:
        checks += 1
        print(f"  {GREEN + '✓' + OFF if ok else RED + '✗' + OFF} {desc}")
        if not ok:
            failures.append(f"비밀번호 변경: {desc}")
    #  Back to the shared one: later sections sign in as this member.
    change(member, new_pw, PW)
    time.sleep(0.4)

    print(f"\n파일 관리 — 브라우저가 MinIO와 직접 주고받는다")
    BK, PX = NEURO, "qa-files/"
    origin = re.match(r"(https?://[^/]+)", MANAGE).group(1)

    # a folder, made the way the console makes one
    mgr.file_post(BK, "folder", "", name="qa-files")
    checks += 1
    if mgr.has_row(BK, "", PX):
        print(f"  {GREEN}✓{OFF} 새 폴더가 목록에 나온다")
    else:
        failures.append("새 폴더가 목록에 나오지 않는다")
        print(f"  {RED}✗{OFF} 새 폴더가 목록에 없다")

    # upload: the app hands out a URL, the bytes go straight to MinIO
    r = mgr.http.post(f"{MANAGE}/files/{BK}/upload-url",
                      data={"csrf": mgr.files_csrf(BK, PX), "prefix": PX,
                            "name": "note.txt"}, timeout=30)
    url = r.json().get("url", "")
    checks += 1
    if url.startswith("/") and "X-Amz-Signature" in url:
        print(f"  {GREEN}✓{OFF} 업로드 주소가 상대 경로 presigned URL이다")
    else:
        failures.append(f"업로드 주소가 이상하다: {url[:60]}")
        print(f"  {RED}✗{OFF} 업로드 주소가 이상하다")

    put = requests.put(origin + url, data=b"qa\n", timeout=60)
    checks += 1
    if put.status_code == 200:
        print(f"  {GREEN}✓{OFF} 브라우저가 앱을 거치지 않고 올린다")
    else:
        failures.append(f"presigned PUT 실패: {put.status_code}")
        print(f"  {RED}✗{OFF} presigned PUT {put.status_code}")

    # download comes back as a redirect to a presigned URL, not a proxied body
    d = mgr.http.get(f"{MANAGE}/files/{BK}/download",
                     params={"key": PX + "note.txt"}, allow_redirects=False, timeout=30)
    checks += 1
    loc = d.headers.get("location", "")
    if d.status_code == 303 and loc.startswith("/") and "X-Amz-Signature" in loc:
        print(f"  {GREEN}✓{OFF} 내려받기도 presigned URL로 넘긴다")
    else:
        failures.append(f"내려받기가 presigned URL이 아니다: {d.status_code}")
        print(f"  {RED}✗{OFF} 내려받기가 presigned URL이 아니다")

    checks += 1
    body = requests.get(origin + loc, timeout=60)
    if body.status_code == 200 and body.content == b"qa\n":
        print(f"  {GREEN}✓{OFF} 올린 내용이 그대로 돌아온다")
    else:
        failures.append("내려받은 내용이 다르다")
        print(f"  {RED}✗{OFF} 내려받은 내용이 다르다")

    # rename
    mgr.file_post(BK, "rename", PX, target=PX + "note.txt", kind="file",
                  name="renamed.txt")
    checks += 1
    if mgr.has_row(BK, PX, PX + "renamed.txt") and not mgr.has_row(BK, PX, PX + "note.txt"):
        print(f"  {GREEN}✓{OFF} 이름을 바꾸면 옛 이름은 사라진다")
    else:
        failures.append("이름 바꾸기가 반영되지 않았다")
        print(f"  {RED}✗{OFF} 이름 바꾸기가 반영되지 않았다")

    # granting straight from a folder lands in that person's real permissions
    checks += 1
    if not check(Mc(Who(user, PW)), ("get", BK, PX + "renamed.txt"), False)[0]:
        failures.append("권한을 주기 전인데 이미 읽힌다")
        print(f"  {RED}✗{OFF} 권한을 주기 전인데 이미 읽힌다")
    else:
        print(f"  {GREEN}✓{OFF} 권한을 주기 전에는 읽지 못한다")

    mgr.http.post(f"{MANAGE}/files/{BK}/grant",
                  data={"csrf": mgr.files_csrf(BK, PX), "prefix": PX,
                        "subject": f"user:{user}", "level": "read"},
                  allow_redirects=False, timeout=60)
    time.sleep(0.5)
    checks += 1
    if check(Mc(Who(user, PW)), ("get", BK, PX + "renamed.txt"), True)[0]:
        print(f"  {GREEN}✓{OFF} 폴더 화면에서 준 권한이 S3에 바로 적용된다")
    else:
        failures.append("폴더 화면에서 준 권한이 적용되지 않았다")
        print(f"  {RED}✗{OFF} 폴더 화면에서 준 권한이 적용되지 않았다")

    checks += 1
    if check(Mc(Who(user, PW)), ("put", BK, PX + "nope.txt"), False)[0]:
        print(f"  {GREEN}✓{OFF} 읽기로 준 권한은 쓰기까지 열어주지 않는다")
    else:
        failures.append("읽기만 줬는데 쓰기가 된다")
        print(f"  {RED}✗{OFF} 읽기만 줬는데 쓰기가 된다")

    # delete refuses unless the name is typed back
    mgr.file_post(BK, "delete", PX, target=PX + "renamed.txt", kind="file",
                  confirm="wrong")
    checks += 1
    if mgr.has_row(BK, PX, PX + "renamed.txt"):
        print(f"  {GREEN}✓{OFF} 이름을 잘못 적으면 지우지 않는다")
    else:
        failures.append("확인 문구가 틀렸는데도 지워졌다")
        print(f"  {RED}✗{OFF} 확인 없이 지워졌다 — 위험")

    mgr.file_post(BK, "delete", PX, target=PX + "renamed.txt", kind="file",
                  confirm="renamed.txt")
    checks += 1
    if not mgr.has_row(BK, PX, PX + "renamed.txt"):
        print(f"  {GREEN}✓{OFF} 이름을 맞게 적으면 지운다")
    else:
        failures.append("확인했는데도 지워지지 않았다")
        print(f"  {RED}✗{OFF} 지워지지 않았다")

    mgr.file_post(BK, "delete", "", target=PX, kind="folder", confirm="qa-files")
    checks += 1
    if not mgr.has_row(BK, "", PX):
        print(f"  {GREEN}✓{OFF} 폴더를 지우면 안의 파일까지 사라진다")
    else:
        failures.append("폴더가 지워지지 않았다")
        print(f"  {RED}✗{OFF} 폴더가 지워지지 않았다")

    print(f"\n버킷을 만들고 설정하고 지운다")
    BK2 = "qa-bucket-test"
    csrf = re.search(r'name="csrf" value="([^"]+)"',
                     mgr.http.get(f"{MANAGE}/files", timeout=30).text).group(1)
    mgr.http.post(f"{MANAGE}/buckets",
                  data={"csrf": csrf, "name": BK2, "versioning": "1",
                        "quota": "2", "quota_unit": "GiB"},
                  allow_redirects=False, timeout=60)
    checks += 1
    page = mgr.http.get(f"{MANAGE}/files", timeout=30).text
    if f'href="{MANAGE_PATH}/files/{BK2}"' in page or f"/files/{BK2}\"" in page:
        print(f"  {GREEN}✓{OFF} 새 버킷이 목록에 나온다")
    else:
        failures.append("새 버킷이 목록에 없다")
        print(f"  {RED}✗{OFF} 새 버킷이 목록에 없다")

    checks += 1
    one = mgr.http.get(f"{MANAGE}/files/{BK2}", timeout=30).text
    if "버전 관리" in one and "꺼짐" not in one and "제한 2.0 GiB" in one:
        print(f"  {GREEN}✓{OFF} 버전 관리와 용량 제한이 실제로 걸렸다")
    else:
        failures.append("버킷 설정이 반영되지 않았다")
        print(f"  {RED}✗{OFF} 버킷 설정이 반영되지 않았다")

    # a bad name is refused with a sentence, not an XML wall
    csrf = re.search(r'name="csrf" value="([^"]+)"',
                     mgr.http.get(f"{MANAGE}/files", timeout=30).text).group(1)
    mgr.http.post(f"{MANAGE}/buckets",
                  data={"csrf": csrf, "name": "Bad_Name"},
                  allow_redirects=False, timeout=60)
    checks += 1
    if "Bad_Name" not in mgr.http.get(f"{MANAGE}/files", timeout=30).text.replace(
            "만들지 못했습니다", ""):
        print(f"  {GREEN}✓{OFF} S3 규칙에 어긋난 이름은 거절한다")
    else:
        failures.append("잘못된 버킷 이름이 통과했다")
        print(f"  {RED}✗{OFF} 잘못된 버킷 이름이 통과했다")

    # something inside it, so emptying is exercised rather than assumed
    r = mgr.http.post(f"{MANAGE}/files/{BK2}/upload-url",
                      data={"csrf": mgr.files_csrf(BK2), "prefix": "", "name": "x.txt"},
                      timeout=30)
    requests.put(origin + r.json()["url"], data=b"x\n", timeout=60)

    csrf = re.search(r'name="csrf" value="([^"]+)"',
                     mgr.http.get(f"{MANAGE}/files/{BK2}", timeout=30).text).group(1)
    mgr.http.post(f"{MANAGE}/buckets/{BK2}/delete",
                  data={"csrf": csrf, "confirm": "wrong", "empty": "1"},
                  allow_redirects=False, timeout=120)
    checks += 1
    if f"/files/{BK2}\"" in mgr.http.get(f"{MANAGE}/files", timeout=30).text:
        print(f"  {GREEN}✓{OFF} 이름을 잘못 적으면 버킷을 지우지 않는다")
    else:
        failures.append("확인 없이 버킷이 지워졌다")
        print(f"  {RED}✗{OFF} 확인 없이 버킷이 지워졌다 — 위험")

    csrf = re.search(r'name="csrf" value="([^"]+)"',
                     mgr.http.get(f"{MANAGE}/files/{BK2}", timeout=30).text).group(1)
    mgr.http.post(f"{MANAGE}/buckets/{BK2}/delete",
                  data={"csrf": csrf, "confirm": BK2, "empty": "1"},
                  allow_redirects=False, timeout=120)
    checks += 1
    if f"/files/{BK2}\"" not in mgr.http.get(f"{MANAGE}/files", timeout=30).text:
        print(f"  {GREEN}✓{OFF} 내용이 있어도 확인하면 버킷째 지운다")
    else:
        failures.append("버킷이 지워지지 않았다")
        print(f"  {RED}✗{OFF} 버킷이 지워지지 않았다")

    print(f"\n찾기 · 여러 개 한 번에 · 공유 링크")
    checks += 1
    found = mgr.http.get(f"{MANAGE}/files/{NEURO}/search",
                         params={"q": "sample_001"}, timeout=60).text
    hits = re.findall(r'data-preview-key="([^"]+)"', found)
    if hits and all("sample_001" in h for h in hits) and len(hits) > 1:
        print(f"  {GREEN}✓{OFF} 하위 폴더까지 뒤져서 {len(hits)}개 찾는다")
    else:
        failures.append(f"찾기 결과가 이상하다: {hits[:3]}")
        print(f"  {RED}✗{OFF} 찾기 결과가 이상하다")

    checks += 1
    none_found = mgr.http.get(f"{MANAGE}/files/{NEURO}/search",
                              params={"q": "존재하지않는이름"}, timeout=60).text
    if "찾은 것이 없습니다" in none_found:
        print(f"  {GREEN}✓{OFF} 없으면 없다고 말한다")
    else:
        failures.append("빈 결과를 말해 주지 않는다")
        print(f"  {RED}✗{OFF} 빈 결과를 말해 주지 않는다")

    # a share link is a presigned URL anyone can follow, for a stated time
    share = mgr.http.get(f"{MANAGE}/files/{NEURO}/share",
                         params={"key": "Hippocampus/MANIFEST.md", "hours": 1},
                         timeout=30).json()
    checks += 1
    anon = requests.get(origin + share.get("url", "/nope"), timeout=30)
    if anon.status_code == 200 and anon.content:
        print(f"  {GREEN}✓{OFF} 공유 링크는 로그인 없이도 그 파일만 열린다")
    else:
        failures.append(f"공유 링크가 열리지 않는다: {anon.status_code}")
        print(f"  {RED}✗{OFF} 공유 링크가 열리지 않는다")

    checks += 1
    other = origin + share["url"].replace("MANIFEST.md", "key.txt")
    if requests.get(other, timeout=30).status_code != 200:
        print(f"  {GREEN}✓{OFF} 그 서명으로 다른 파일은 열리지 않는다")
    else:
        failures.append("공유 링크로 다른 파일까지 열린다")
        print(f"  {RED}✗{OFF} 공유 링크로 다른 파일까지 열린다 — 위험")

    # bulk: three files into a folder, then away again
    mgr.file_post(NEURO, "folder", "", name="qa-bulk")
    made = []
    for n in ("a.txt", "b.txt", "c.txt"):
        r = mgr.http.post(f"{MANAGE}/files/{NEURO}/upload-url",
                          data={"csrf": mgr.files_csrf(NEURO, "qa-bulk/"),
                                "prefix": "qa-bulk/", "name": n}, timeout=30)
        requests.put(origin + r.json()["url"], data=b"bulk\n", timeout=60)
        made.append("qa-bulk/" + n)

    mgr.http.post(f"{MANAGE}/files/{NEURO}/bulk",
                  data=[("csrf", mgr.files_csrf(NEURO, "qa-bulk/")),
                        ("prefix", "qa-bulk/"), ("action", "move"),
                        ("target", "qa-bulk/moved/")] + [("keys", k) for k in made],
                  allow_redirects=False, timeout=120)
    checks += 1
    moved = mgr.listing(NEURO, "qa-bulk/moved/")
    if all(f'data-delete="qa-bulk/moved/{n}"' in moved for n in ("a.txt", "b.txt", "c.txt")):
        print(f"  {GREEN}✓{OFF} 고른 파일 3개를 한 번에 옮긴다")
    else:
        failures.append("한 번에 옮기기가 안 됐다")
        print(f"  {RED}✗{OFF} 한 번에 옮기기가 안 됐다")

    now = ["qa-bulk/moved/" + n for n in ("a.txt", "b.txt", "c.txt")]
    mgr.http.post(f"{MANAGE}/files/{NEURO}/bulk",
                  data=[("csrf", mgr.files_csrf(NEURO, "qa-bulk/moved/")),
                        ("prefix", "qa-bulk/moved/"), ("action", "delete"),
                        ("confirm", "2")] + [("keys", k) for k in now],
                  allow_redirects=False, timeout=120)
    checks += 1
    if 'data-delete="qa-bulk/moved/a.txt"' in mgr.listing(NEURO, "qa-bulk/moved/"):
        print(f"  {GREEN}✓{OFF} 개수를 잘못 적으면 한 개도 지우지 않는다")
    else:
        failures.append("개수 확인이 틀렸는데도 지워졌다")
        print(f"  {RED}✗{OFF} 개수 확인 없이 지워졌다 — 위험")

    mgr.http.post(f"{MANAGE}/files/{NEURO}/bulk",
                  data=[("csrf", mgr.files_csrf(NEURO, "qa-bulk/moved/")),
                        ("prefix", "qa-bulk/moved/"), ("action", "delete"),
                        ("confirm", "3")] + [("keys", k) for k in now],
                  allow_redirects=False, timeout=120)
    checks += 1
    if 'data-delete="qa-bulk/moved/a.txt"' not in mgr.listing(NEURO, "qa-bulk/moved/"):
        print(f"  {GREEN}✓{OFF} 개수를 맞게 적으면 고른 것을 모두 지운다")
    else:
        failures.append("한 번에 지우기가 안 됐다")
        print(f"  {RED}✗{OFF} 한 번에 지우기가 안 됐다")
    mgr.file_post(NEURO, "delete", "", target="qa-bulk/", kind="folder", confirm="qa-bulk")

    print(f"\n일반 사용자 계정으로는 접근 관리자에 로그인되지 않는다  "
          f"{GREY}— 아니면 아무나 스스로에게 권한을 줄 수 있다{OFF}")
    for who in (user, member):
        checks += 1
        resp = requests.post(f"{MANAGE}/login", allow_redirects=False,
                             data={"access_key": who, "secret_key": PW}, timeout=30)
        if "bidas_admin" in resp.cookies:
            failures.append(f"접근 관리자 로그인: 일반 사용자 {who} 가 들어가졌다")
            print(f"  {RED}✗{OFF} {who:18} 세션이 발급됐다")
        else:
            print(f"  {GREEN}✓{OFF} {who:18} 거부됨")

    print(f"\nrclone은 no_check_bucket 없이는 업로드하지 못한다  "
          f"{GREY}— /upload.html 이 그렇게 안내하고 있다{OFF}")
    mgr.set_grants("user", user, {(NEURO, "Hippocampus/"): "write"})
    time.sleep(0.4)
    rc = Rclone(Who(user, PW))
    checks += 2
    if rc.put_naive(NEURO, "Hippocampus/naive.txt"):
        failures.append("rclone이 no_check_bucket 없이도 업로드에 성공했다 - 정책에 CreateBucket이 들어갔다는 뜻")
        print(f"  {RED}✗{OFF} rclone  설정 없이도 업로드됨 (정책이 너무 넓다)")
    else:
        print(f"  {GREEN}✓{OFF} rclone  설정 없이는 CreateBucket 403으로 거부")
    if rc.put(NEURO, "Hippocampus/configured.txt"):
        print(f"  {GREEN}✓{OFF} rclone  안내대로 설정하면 업로드된다")
        rc.delete(NEURO, "Hippocampus/configured.txt")
    else:
        failures.append("안내대로 설정한 rclone이 업로드하지 못했다")
        print(f"  {RED}✗{OFF} rclone  안내대로 설정해도 업로드 실패")

    print(f"\n저장 전 미리보기가 바뀌는 내용을 보여 준다")
    mgr.set_grants("user", user, {(NEURO, "Hippocampus/"): "read"})
    html = mgr.preview("user", user, {(NEURO, "Hippocampus/"): "write",
                                      (ARRAY, "STG/"): "read"})
    checks += 2
    #  One vocabulary across the whole app: the preview must speak it too.
    wants = ["Hippocampus", "STG", "올리기까지"]
    if all(w in html for w in wants):
        print(f"  {GREEN}✓{OFF} 미리보기에 바뀌는 경로와 권한이 모두 보인다")
    else:
        failures.append("미리보기에 변경 내용이 빠졌다")
        print(f"  {RED}✗{OFF} 미리보기 내용 부족")
    stale = [w for w in ("읽기+쓰기", "상속 읽기", ">읽기<", ">쓰기<") if w in html]
    if stale:
        failures.append(f"미리보기가 옛 권한 용어를 쓴다: {stale}")
        print(f"  {RED}✗{OFF} 옛 용어가 남아 있다 {stale}")
    else:
        print(f"  {GREEN}✓{OFF} 옛 권한 용어(읽기/쓰기/상속 읽기)가 남아 있지 않다")

    print(f"\n‘볼 수 있는 것’ 화면이 실제 권한과 맞는다")
    reach = mgr.reach("user", user)
    checks += 1
    if "Hippocampus" in reach and "Cerebellum" not in reach:
        print(f"  {GREEN}✓{OFF} 권한 있는 폴더만 나온다")
    else:
        failures.append("‘볼 수 있는 것’ 화면이 실제 권한과 다르다")
        print(f"  {RED}✗{OFF} 화면 내용이 권한과 다르다")

    print(f"\n웹사이트의 모든 쪽에서 관리 화면으로 들어갈 수 있다")
    #  The menu is repeated in every page of the site, and most of those pages
    #  are not in this repository, so the link is injected into the response.
    #  It was on the home page only for a while, which is what this catches.
    origin = re.match(r"https?://[^/]+", MANAGE).group(0)
    for path in ("/", "/manual.html", "/upload.html"):
        checks += 1
        try:
            body = requests.get(origin + path, timeout=30).text
        except Exception as exc:
            failures.append(f"{path} 를 받지 못했다: {exc}")
            print(f"  {RED}✗{OFF} {path}  받지 못했다")
            continue
        if f'href="{MANAGE_PATH}/"' in body and body.count("<div") == body.count("</div>"):
            print(f"  {GREEN}✓{OFF} {path}  링크 있음 · div 균형 맞음")
        elif f'href="{MANAGE_PATH}/"' not in body:
            failures.append(f"{path} 에 관리 화면 링크가 없다")
            print(f"  {RED}✗{OFF} {path}  링크 없음")
        else:
            failures.append(f"{path} 의 div 짝이 맞지 않는다")
            print(f"  {RED}✗{OFF} {path}  div 짝이 맞지 않는다")

    print("\n" + "─" * 60)
    if failures:
        print(f"{RED}{len(failures)}개 실패{OFF} / 검사 {checks}개")
        for f in failures:
            print(f"  - {f}")
        return 1
    print(f"{GREEN}전부 통과{OFF} — 검사 {checks}개, 클라이언트 3종")
    return 0


if __name__ == "__main__":
    sys.exit(main())
