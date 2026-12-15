"""BIDAS access manager.

One screen does the thing people actually come here for: tick folders for a
person, press save. Everything that makes MinIO hard -- policy documents,
prefix conditions, STS keys -- is generated or hidden, and reachable read-only
under 'advanced' for when something has to be explained.
"""

from __future__ import annotations

import base64
import html
import json
import os
import time
from dataclasses import dataclass, field
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .auth import COOKIE, Sessions
from .policy import (
    NONE,
    READ,
    WRITE,
    AccessSpec,
    Grant,
    PolicyError,
    build_policy,
    normalise_prefix,
)
from .store import PASSWORD_LEN, Store, StoreError, Subject, change_own_password

#: One word per level, for every screen in the app. Two names for the same
#: thing is exactly what this dictionary exists to prevent -- the words say
#: what the person can DO, because "읽기 / 쓰기" told a reader nothing about
#: whether that meant downloading, uploading or both.
LEVEL_WORD = {NONE: "없음", READ: "내려받기", WRITE: "올리기까지"}
#: The same words, spelled out once, where there is room to explain them.
LEVEL_HELP = {
    NONE: "아무것도 할 수 없습니다",
    READ: "파일을 내려받을 수 있습니다",
    WRITE: "내려받기에 더해 올리기·덮어쓰기·지우기까지 됩니다",
}

BASE_PATH = os.environ.get("ADMIN_BASE_PATH", "").rstrip("/")
DEFAULT_ENDPOINT = os.environ.get("MINIO_ENDPOINT", "minio:9000")
DEFAULT_SECURE = os.environ.get("MINIO_SECURE", "false").lower() == "true"
#: What people put in `rclone config create ... endpoint` -- the public
#: address, not ours.
S3_PUBLIC = os.environ.get("S3_PUBLIC_ENDPOINT", "https://bidas.kaist.ac.kr")
SITE_NAME = os.environ.get("ADMIN_SITE_NAME", "BIDAS")
#: Where the MinIO console sits on the same host. The sidebar links into it so
#: the two read as one product -- this screen is the access section of the
#: console, not a separate tool. Set to "" to drop those links entirely.
CONSOLE_PATH = os.environ.get("CONSOLE_PATH", "/minio").rstrip("/")

HERE = os.path.dirname(__file__)
# No root_path: the proxy strips the prefix, so every route here really is at
# the root, and BASE_PATH is put back by hand on the links the templates write.
# Setting FastAPI's root_path as well breaks mounted sub-apps -- StaticFiles
# subtracts the prefix a second time and answers 404 for every asset.
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))
sessions = Sessions()


# ── form field names that survive any folder name ────────────────────────
def field_name(bucket: str, prefix: str) -> str:
    raw = json.dumps([bucket, prefix], ensure_ascii=False).encode()
    return "g:" + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(token: str) -> tuple[str, str]:
    pad = "=" * (-len(token) % 4)
    bucket, prefix = json.loads(base64.urlsafe_b64decode(token + pad).decode())
    return bucket, prefix


def browse_field(bucket: str) -> str:
    return "b:" + base64.urlsafe_b64encode(bucket.encode()).decode().rstrip("=")


def spec_from_form(form) -> AccessSpec:
    grants: list[Grant] = []
    browsable: set[str] = set()
    for key, value in form.multi_items():
        if key.startswith("g:") and value in (READ, WRITE):
            bucket, prefix = _decode(key[2:])
            grants.append(Grant(bucket=bucket, prefix=prefix, level=value))
        elif key.startswith("b:") and value:
            pad = "=" * (-len(key[2:]) % 4)
            browsable.add(base64.urlsafe_b64decode(key[2:] + pad).decode())
    # A browse toggle on a bucket nobody has a grant in would hand out the
    # whole file list for nothing; drop it.
    browsable &= {g.bucket for g in grants}
    return AccessSpec(grants=tuple(grants), browsable=frozenset(browsable))


# ── the folder tree, as the grid shows it ────────────────────────────────
@dataclass
class Node:
    bucket: str
    prefix: str  # "" at the bucket row
    label: str
    level: str
    inherited: Grant | None
    children: list["Node"] = field(default_factory=list)
    loaded: bool = False

    @property
    def field(self) -> str:
        return field_name(self.bucket, self.prefix)

    @property
    def depth(self) -> int:
        return self.prefix.count("/")

    @property
    def path(self) -> str:
        return f"{self.bucket}/{self.prefix}"


def build_tree(store: Store, spec: AccessSpec, buckets: list[str], expand: set[str]) -> list[Node]:
    """Bucket rows, with every granted path pre-expanded so a save never
    silently drops a grant that was out of sight."""
    for g in spec.grants:
        parts = g.prefix.rstrip("/").split("/") if g.prefix else []
        for i in range(len(parts)):
            expand.add(f"{g.bucket}/{'/'.join(parts[:i])}".rstrip("/") + "/")
        expand.add(f"{g.bucket}/")

    def walk(bucket: str, prefix: str) -> list[Node]:
        kids = []
        for folder in store.folders(bucket, prefix):
            node = Node(
                bucket=bucket,
                prefix=folder,
                label=folder[len(prefix) :].rstrip("/"),
                level=_own_level(spec, bucket, folder),
                inherited=spec.inherited_from(bucket, folder),
            )
            if f"{bucket}/{folder}" in expand:
                node.children = walk(bucket, folder)
                node.loaded = True
            kids.append(node)
        return kids

    out = []
    for bucket in buckets:
        node = Node(
            bucket=bucket,
            prefix="",
            label=bucket,
            level=_own_level(spec, bucket, ""),
            inherited=None,
        )
        if f"{bucket}/" in expand:
            node.children = walk(bucket, "")
            node.loaded = True
        out.append(node)
    return out


def _own_level(spec: AccessSpec, bucket: str, prefix: str) -> str:
    for g in spec.grants:
        if g.bucket == bucket and g.prefix == prefix:
            return g.level
    return NONE


# ── request plumbing ─────────────────────────────────────────────────────
def current(request: Request):
    return sessions.get(request.cookies.get(COOKIE))


def page(request: Request, name: str, **ctx) -> HTMLResponse:
    session = current(request)
    flash = None
    if session is not None:
        flash, session.flash = session.flash, None
    return templates.TemplateResponse(
        request,
        name,
        {
            "base": BASE_PATH,
            "site_name": SITE_NAME,
            "console": CONSOLE_PATH,
            "s3_public": S3_PUBLIC,
            "session": session,
            "flash": flash,
            "csrf": session.csrf if session else "",
            "field_name": field_name,
            "browse_field": browse_field,
            "quote": quote,
            "LEVELS": tuple(LEVEL_WORD.items()),
            "WORD": LEVEL_WORD,
            "HELP": LEVEL_HELP,
            **ctx,
        },
    )


def need_login(request: Request):
    return RedirectResponse(f"{BASE_PATH}/login", status_code=303)


def check_csrf(request: Request, token: str) -> bool:
    session = current(request)
    return bool(session and token and token == session.csrf)


# ── sign in ──────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
def root(request: Request):
    if current(request) is None:
        return need_login(request)
    return RedirectResponse(f"{BASE_PATH}/people", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if current(request) is not None:
        return RedirectResponse(f"{BASE_PATH}/people", status_code=303)
    return page(request, "login.html", endpoint=DEFAULT_ENDPOINT, error=None)


@app.post("/login", response_class=HTMLResponse)
def login(request: Request, access_key: str = Form(...), secret_key: str = Form(...)):
    try:
        sid = sessions.login(DEFAULT_ENDPOINT, access_key, secret_key, DEFAULT_SECURE)
    except StoreError as exc:
        return page(
            request,
            "login.html",
            endpoint=DEFAULT_ENDPOINT,
            error=f"로그인할 수 없습니다: {exc}",
        )
    resp = RedirectResponse(f"{BASE_PATH}/people", status_code=303)
    resp.set_cookie(COOKIE, sid, httponly=True, samesite="strict", path=BASE_PATH or "/")
    return resp


@app.post("/logout")
def logout(request: Request):
    sessions.logout(request.cookies.get(COOKIE))
    resp = RedirectResponse(f"{BASE_PATH}/login", status_code=303)
    resp.delete_cookie(COOKIE, path=BASE_PATH or "/")
    return resp


# ── a person's own password ──────────────────────────────────────────────
#  No sign-in and no admin keys: the change is signed with the person's own
#  current password, which is all MinIO asks for (see change_own_password).
#  It sits under the admin prefix only because that is what the proxy
#  routes here, and the same network rule as the console applies to it.
#
#  Failures are counted per account name, not per address: behind two
#  proxies the address is the proxy's. Five wrong guesses close this page to
#  that name for a quarter of an hour; the S3 API itself is untouched.
PW_TRIES, PW_WINDOW = 5, 15 * 60
_pw_fails: dict[str, list[float]] = {}


def _pw_blocked(user: str) -> bool:
    now = time.time()
    recent = [t for t in _pw_fails.get(user, []) if now - t < PW_WINDOW]
    _pw_fails[user] = recent
    return len(recent) >= PW_TRIES


def _pw_page(request: Request, **ctx) -> HTMLResponse:
    ctx.setdefault("error", None)
    ctx.setdefault("done", None)
    ctx.setdefault("user", "")
    return page(request, "password.html", pw_len=PASSWORD_LEN, **ctx)


@app.get("/password", response_class=HTMLResponse)
def password_form(request: Request, user: str = ""):
    return _pw_page(request, user=user.strip()[:64])


@app.post("/password", response_class=HTMLResponse)
def password_change(
    request: Request,
    user: str = Form(...),
    current_password: str = Form(...),
    new_password: str = Form(...),
    new_password2: str = Form(...),
):
    user = user.strip()
    lo, hi = PASSWORD_LEN
    error = None
    if _pw_blocked(user):
        error = "비밀번호를 여러 번 틀려서 잠시 막아 두었습니다. 15분 뒤에 다시 해 주세요."
    elif new_password != new_password2:
        error = "새 비밀번호 두 칸이 서로 다릅니다."
    elif not lo <= len(new_password) <= hi:
        error = f"새 비밀번호는 {lo}–{hi}자여야 합니다."
    elif new_password == current_password:
        error = "새 비밀번호가 지금 비밀번호와 같습니다."
    else:
        try:
            change_own_password(DEFAULT_ENDPOINT, DEFAULT_SECURE, user, current_password, new_password)
        except StoreError as exc:
            _pw_fails.setdefault(user, []).append(time.time())
            error = str(exc)
    if error:
        return _pw_page(request, user=user, error=error)
    _pw_fails.pop(user, None)
    return _pw_page(request, user=user, done=True)


# ── people ───────────────────────────────────────────────────────────────
@app.get("/people", response_class=HTMLResponse)
def people(request: Request, tab: str = "users"):
    session = current(request)
    if session is None:
        return need_login(request)
    store = session.store()
    try:
        users, groups = store.users(), store.groups()
        # Group policies are read once and reused: a user's row has to count
        # what their groups give them too, or somebody with access only
        # through a group reads as having none.
        group_specs = {g.name: store.access_of(g) for g in groups}
        summaries = {("group", g.name): _summary(group_specs[g.name]) for g in groups}
        for u in users:
            own = store.access_of(u)
            inherited = [group_specs[g] for g in u.groups if g in group_specs]
            summaries[("user", u.name)] = _summary(own, inherited)
    except StoreError as exc:
        return page(request, "error.html", message=str(exc))
    return page(
        request,
        "people.html",
        users=users,
        groups=groups,
        summaries=summaries,
        tab=tab,
    )


@dataclass
class Summary:
    """What one person's access adds up to, for the list page.

    Kept structured rather than pre-joined into a sentence so the template can
    give write and group-derived access their own badges -- the two things a
    reader scanning the list is actually looking for."""

    buckets: int = 0
    folders: int = 0
    write: bool = False
    from_group: bool = False
    group_only: bool = False

    @property
    def empty(self) -> bool:
        return not (self.buckets or self.folders)

    @property
    def scope(self) -> str:
        bits = []
        if self.buckets:
            bits.append(f"버킷 {self.buckets}개 전체")
        if self.folders:
            bits.append(f"폴더 {self.folders}개")
        return " · ".join(bits)


def _summary(spec: AccessSpec, inherited: list[AccessSpec] | None = None) -> Summary:
    grants = list(spec.grants)
    from_group = [g for other in (inherited or []) for g in other.grants]
    everything = grants + from_group
    return Summary(
        buckets=sum(1 for g in everything if g.whole_bucket),
        folders=sum(1 for g in everything if not g.whole_bucket),
        write=any(g.level == WRITE for g in everything),
        from_group=bool(from_group),
        group_only=bool(from_group and not grants),
    )


@app.get("/people/{kind}/{name}", response_class=HTMLResponse)
def subject_page(request: Request, kind: str, name: str, tab: str = "access", expand: str = ""):
    session = current(request)
    if session is None:
        return need_login(request)
    if kind not in ("user", "group"):
        return page(request, "error.html", message="알 수 없는 대상입니다.")
    store = session.store()
    try:
        subject = store.subject(kind, name)
        spec = store.access_of(subject)
        buckets = store.buckets()
        expanded = {e for e in expand.split("|") if e}
        tree = build_tree(store, spec, buckets, expanded)
        keys = store.access_keys(name) if kind == "user" else []
        effective = store.effective_access(subject) if kind == "user" else [(spec, "그룹")]
        all_users = [u.name for u in store.users()] if kind == "group" else []
        doc = store.policy_doc(subject.managed_policy) if tab == "policy" else None
    except StoreError as exc:
        return page(request, "error.html", message=str(exc))
    return page(
        request,
        "subject.html",
        subject=subject,
        spec=spec,
        tree=tree,
        tab=tab,
        keys=keys,
        effective=effective,
        resolved=_resolve(effective),
        root_blocked=_root_blocked(effective),
        expand=expand,
        all_users=all_users,
        doc=json.dumps(doc, indent=2, ensure_ascii=False) if doc else "",
    )


@dataclass
class Reach:
    """One line of 'what this person can actually get at'."""

    bucket: str
    prefix: str
    level: str
    via: str
    browsable: bool = False

    @property
    def path(self) -> str:
        return f"{self.bucket}/{self.prefix}" if self.prefix else self.bucket


def _root_blocked(effective: list[tuple[AccessSpec, str]]) -> list[str]:
    """Buckets where `rclone lsd bidas:<bucket>` will be refused.

    Only where the person has folder grants but not the whole bucket, and the
    browse toggle is off. Saying it about a bucket they hold outright would be
    advice that is simply wrong.
    """
    out: set[str] = set()
    for spec, _ in effective:
        whole = {g.bucket for g in spec.grants if g.whole_bucket}
        for g in spec.grants:
            if g.bucket not in whole and g.bucket not in spec.browsable:
                out.add(g.bucket)
    return sorted(out)


def _resolve(effective: list[tuple[AccessSpec, str]]) -> list[Reach]:
    out: list[Reach] = []
    for spec, via in effective:
        for g in sorted(spec.grants):
            out.append(
                Reach(g.bucket, g.prefix, g.level, via, g.bucket in spec.browsable)
            )
    return out


# ── the grid: preview, then save ─────────────────────────────────────────
@app.post("/people/{kind}/{name}/preview", response_class=HTMLResponse)
async def preview(request: Request, kind: str, name: str):
    session = current(request)
    if session is None:
        return need_login(request)
    form = await request.form()
    if not check_csrf(request, str(form.get("csrf", ""))):
        return HTMLResponse("<p class='bad'>세션이 만료되었습니다. 새로고침해 주세요.</p>", 403)
    store = session.store()
    try:
        subject = store.subject(kind, name)
        before = store.access_of(subject)
        after = spec_from_form(form)
    except (StoreError, PolicyError) as exc:
        return HTMLResponse(f"<p class='bad'>{exc}</p>", 400)
    return page(
        request,
        "_diff.html",
        subject=subject,
        changes=_diff(before, after),
        payload=_payload(form),
        after=after,
    )


def _payload(form) -> list[tuple[str, str]]:
    return [
        (k, v)
        for k, v in form.multi_items()
        if (k.startswith("g:") and v in (READ, WRITE)) or k.startswith("b:")
    ]


@dataclass
class Change:
    path: str
    before: str
    after: str
    kind: str  # added | removed | changed | browse


def _diff(before: AccessSpec, after: AccessSpec) -> list[Change]:
    from .policy import normalise

    b = {(g.bucket, g.prefix): g.level for g in normalise(before.grants)}
    a = {(g.bucket, g.prefix): g.level for g in normalise(after.grants)}
    out: list[Change] = []
    for key in sorted(set(b) | set(a)):
        path = key[0] + ("/" + key[1] if key[1] else "")
        old, new = b.get(key, NONE), a.get(key, NONE)
        if old == new:
            continue
        kind = "added" if old == NONE else "removed" if new == NONE else "changed"
        out.append(Change(path, old, new, kind))
    for bucket in sorted(set(before.browsable) ^ set(after.browsable)):
        on = bucket in after.browsable
        out.append(
            Change(bucket, "꺼짐" if on else "켜짐", "켜짐" if on else "꺼짐", "browse")
        )
    return out


@app.post("/people/{kind}/{name}/access")
async def save_access(request: Request, kind: str, name: str):
    session = current(request)
    if session is None:
        return need_login(request)
    form = await request.form()
    if not check_csrf(request, str(form.get("csrf", ""))):
        return page(request, "error.html", message="세션이 만료되었습니다.")
    store = session.store()
    try:
        subject = store.subject(kind, name)
        session.flash = store.save_access(subject, spec_from_form(form))
    except (StoreError, PolicyError) as exc:
        session.flash = f"저장하지 못했습니다: {exc}"
    return RedirectResponse(
        f"{BASE_PATH}/people/{kind}/{quote(name)}?tab=reach", status_code=303
    )


@app.get("/tree/{kind}/{name}", response_class=HTMLResponse)
def tree_rows(request: Request, kind: str, name: str, bucket: str, prefix: str = ""):
    """One level of folders, fetched when a row is opened."""
    session = current(request)
    if session is None:
        return HTMLResponse("", 401)
    store = session.store()
    try:
        subject = store.subject(kind, name)
        spec = store.access_of(subject)
        kids = [
            Node(
                bucket=bucket,
                prefix=f,
                label=f[len(prefix) :].rstrip("/"),
                level=_own_level(spec, bucket, f),
                inherited=spec.inherited_from(bucket, f),
            )
            for f in store.folders(bucket, prefix)
        ]
    except StoreError as exc:
        return HTMLResponse(
            f"<tr><td colspan='2' class='bad'>{html.escape(str(exc))}</td></tr>", 200)
    if not kids:
        #  A row the script can find again. Without data-depth and data-path
        #  it is not recognised as a child of the row above, so collapsing
        #  leaves it behind and the next open stacks another one on top.
        depth = prefix.count("/") + 1
        path = html.escape(f"{bucket}/{prefix}", quote=True)
        return HTMLResponse(
            f'<tr class="note-row" data-depth="{depth}" data-path="{path}">'
            f'<td colspan="2" style="padding-left:{depth * 18 + 12}px">'
            "하위 폴더가 없습니다</td></tr>"
        )
    return page(request, "_rows.html", nodes=kids, subject_kind=kind, subject_name=name)


# ── accounts ─────────────────────────────────────────────────────────────
@app.get("/people/new", response_class=HTMLResponse)
def new_user_form(request: Request, kind: str = "user"):
    session = current(request)
    if session is None:
        return need_login(request)
    try:
        users = [u.name for u in session.store().users()]
    except StoreError as exc:
        return page(request, "error.html", message=str(exc))
    return page(request, "new.html", kind=kind, users=users, error=None)


@app.post("/people/new")
async def new_user(request: Request):
    session = current(request)
    if session is None:
        return need_login(request)
    form = await request.form()
    if not check_csrf(request, str(form.get("csrf", ""))):
        return page(request, "error.html", message="세션이 만료되었습니다.")
    kind = str(form.get("kind", "user"))
    name = str(form.get("name", "")).strip()
    store = session.store()
    try:
        if kind == "user":
            store.add_user(name, str(form.get("password", "")))
        else:
            members = [str(v) for v in form.getlist("members")]
            store.set_group_members(name, members)
        session.flash = f"'{name}'을(를) 만들었습니다. 이제 폴더 권한을 정해 주세요."
    except StoreError as exc:
        try:
            users = [u.name for u in store.users()]
        except StoreError:
            users = []
        return page(request, "new.html", kind=kind, users=users, error=str(exc))
    return RedirectResponse(f"{BASE_PATH}/people/{kind}/{quote(name)}", status_code=303)


@app.post("/people/user/{name}/password")
async def set_password(request: Request, name: str):
    session = current(request)
    if session is None:
        return need_login(request)
    form = await request.form()
    if not check_csrf(request, str(form.get("csrf", ""))):
        return page(request, "error.html", message="세션이 만료되었습니다.")
    try:
        session.store().set_password(name, str(form.get("password", "")))
        session.flash = "비밀번호를 바꿨습니다."
    except StoreError as exc:
        session.flash = f"비밀번호를 바꾸지 못했습니다: {exc}"
    return RedirectResponse(
        f"{BASE_PATH}/people/user/{quote(name)}?tab=account", status_code=303
    )


@app.post("/people/user/{name}/status")
async def set_status(request: Request, name: str):
    session = current(request)
    if session is None:
        return need_login(request)
    form = await request.form()
    if not check_csrf(request, str(form.get("csrf", ""))):
        return page(request, "error.html", message="세션이 만료되었습니다.")
    enable = str(form.get("enable", "")) == "1"
    try:
        session.store().set_enabled(name, enable)
        session.flash = "계정을 사용함으로 바꿨습니다." if enable else "계정을 잠갔습니다."
    except StoreError as exc:
        session.flash = str(exc)
    return RedirectResponse(
        f"{BASE_PATH}/people/user/{quote(name)}?tab=account", status_code=303
    )


@app.post("/people/user/{name}/keys")
async def add_key(request: Request, name: str):
    session = current(request)
    if session is None:
        return need_login(request)
    form = await request.form()
    if not check_csrf(request, str(form.get("csrf", ""))):
        return page(request, "error.html", message="세션이 만료되었습니다.")
    store = session.store()
    try:
        subject = store.subject("user", name)
        created = store.add_access_key(name, str(form.get("label", "")) or None)
    except StoreError as exc:
        session.flash = f"접근 키를 만들지 못했습니다: {exc}"
        return RedirectResponse(
            f"{BASE_PATH}/people/user/{quote(name)}?tab=account", status_code=303
        )
    return page(request, "key.html", subject=subject, created=created)


@app.post("/people/user/{name}/keys/{access_key}/delete")
async def drop_key(request: Request, name: str, access_key: str):
    session = current(request)
    if session is None:
        return need_login(request)
    form = await request.form()
    if not check_csrf(request, str(form.get("csrf", ""))):
        return page(request, "error.html", message="세션이 만료되었습니다.")
    try:
        session.store().remove_access_key(access_key)
        session.flash = "접근 키를 삭제했습니다."
    except StoreError as exc:
        session.flash = str(exc)
    return RedirectResponse(
        f"{BASE_PATH}/people/user/{quote(name)}?tab=account", status_code=303
    )


@app.post("/people/group/{name}/members")
async def set_members(request: Request, name: str):
    session = current(request)
    if session is None:
        return need_login(request)
    form = await request.form()
    if not check_csrf(request, str(form.get("csrf", ""))):
        return page(request, "error.html", message="세션이 만료되었습니다.")
    try:
        session.store().set_group_members(name, [str(v) for v in form.getlist("members")])
        session.flash = "구성원을 바꿨습니다."
    except StoreError as exc:
        session.flash = str(exc)
    return RedirectResponse(
        f"{BASE_PATH}/people/group/{quote(name)}?tab=account", status_code=303
    )


# ── usage ────────────────────────────────────────────────────────────────
# ── files ────────────────────────────────────────────────────────────────
#
# The bytes never pass through this process. Listing and renaming happen here
# because they are cheap metadata calls, but reads and writes are handed to
# the browser as presigned URLs: the proxy routes anything carrying
# X-Amz-Signature straight to MinIO, so they work on this very origin.


def _browser_host(request: Request) -> str:
    """The host the browser will put in the Host header, which SigV4 signs."""
    fwd = request.headers.get("x-forwarded-host", "")
    return (fwd.split(",")[0].strip() if fwd else "") or request.url.netloc


def _crumbs(bucket: str, prefix: str) -> list[dict]:
    out = [{"label": bucket, "prefix": ""}]
    walked = ""
    for part in [p for p in prefix.split("/") if p]:
        walked += part + "/"
        out.append({"label": part, "prefix": walked})
    return out


@app.get("/files", response_class=HTMLResponse)
def files_root(request: Request):
    session = current(request)
    if session is None:
        return need_login(request)
    store = session.store()
    try:
        raw = store.usage()
        buckets = store.buckets()
    except StoreError as exc:
        return page(request, "error.html", message=str(exc))
    per = raw.get("bucketsUsageInfo", {}) or {}
    rows = [
        {
            "bucket": b,
            "size": (per.get(b) or {}).get("size", 0),
            "objects": (per.get(b) or {}).get("objectsCount", 0),
        }
        for b in buckets
    ]
    sort = request.query_params.get("sort", "size")
    down = request.query_params.get("dir", "desc") == "desc"
    keys = {"name": lambda r: r["bucket"].lower(),
            "size": lambda r: r["size"],
            "files": lambda r: r["objects"]}
    rows.sort(key=keys.get(sort, keys["size"]), reverse=down)
    return page(request, "files.html", rows=rows, nav="files",
                sort=sort, dir="desc" if down else "asc")


# ── buckets ──────────────────────────────────────────────────────────────
@app.post("/buckets")
def bucket_create(
    request: Request, csrf: str = Form(...), name: str = Form(...),
    versioning: str = Form(""), quota: str = Form(""), quota_unit: str = Form("GiB"),
):
    session = current(request)
    if session is None or not check_csrf(request, csrf):
        return need_login(request)
    name = name.strip().lower()
    mult = {"GiB": 1 << 30, "TiB": 1 << 40}.get(quota_unit, 1 << 30)
    try:
        size = int(float(quota) * mult) if quota.strip() else 0
    except ValueError:
        session.flash = "용량 제한은 숫자로 적어 주세요."
        return RedirectResponse(f"{BASE_PATH}/files", status_code=303)
    try:
        session.store().create_bucket(name, versioning=bool(versioning), quota=size)
        session.flash = f"‘{name}’ 버킷을 만들었습니다."
        return RedirectResponse(f"{BASE_PATH}/files/{quote(name)}", status_code=303)
    except StoreError as exc:
        session.flash = f"만들지 못했습니다: {exc}"
    return RedirectResponse(f"{BASE_PATH}/files", status_code=303)


@app.post("/buckets/{bucket}/delete")
def bucket_delete(
    request: Request, bucket: str, csrf: str = Form(...),
    confirm: str = Form(""), empty: str = Form(""),
):
    session = current(request)
    if session is None or not check_csrf(request, csrf):
        return need_login(request)
    back = f"{BASE_PATH}/files"
    # A bucket is the largest thing anyone can destroy here, so the name has
    # to be typed and emptying a non-empty one is a separate, explicit yes.
    if confirm.strip() != bucket:
        session.flash = "버킷 이름을 똑같이 입력해 주세요. 아무것도 지우지 않았습니다."
        return RedirectResponse(back, status_code=303)
    try:
        n = session.store().delete_bucket(bucket, empty_first=bool(empty))
        session.flash = (
            f"‘{bucket}’ 버킷을 지웠습니다."
            + (f" 안에 있던 파일 {n:,}개도 함께 사라졌습니다." if n else "")
        )
    except StoreError as exc:
        session.flash = f"지우지 못했습니다: {exc}"
    return RedirectResponse(back, status_code=303)


@app.post("/buckets/{bucket}/settings")
def bucket_settings(
    request: Request, bucket: str, csrf: str = Form(...),
    versioning: str = Form(""), quota: str = Form(""), quota_unit: str = Form("GiB"),
):
    session = current(request)
    if session is None or not check_csrf(request, csrf):
        return need_login(request)
    back = f"{BASE_PATH}/files/{quote(bucket)}"
    store = session.store()
    mult = {"GiB": 1 << 30, "TiB": 1 << 40}.get(quota_unit, 1 << 30)
    try:
        size = int(float(quota) * mult) if quota.strip() else 0
    except ValueError:
        session.flash = "용량 제한은 숫자로 적어 주세요."
        return RedirectResponse(back, status_code=303)
    try:
        store.set_versioning(bucket, bool(versioning))
        store.set_quota(bucket, size)
        session.flash = (
            "버킷 설정을 저장했습니다 — 버전 관리 "
            + ("켬" if versioning else "끔")
            + (f", 용량 제한 {quota} {quota_unit}" if size else ", 용량 제한 없음")
        )
    except StoreError as exc:
        session.flash = f"저장하지 못했습니다: {exc}"
    return RedirectResponse(back, status_code=303)


@app.get("/files/{bucket}", response_class=HTMLResponse)
def files_in(
    request: Request, bucket: str, prefix: str = "", after: str = "",
    sort: str = "name", dir: str = "asc",
):
    session = current(request)
    if session is None:
        return need_login(request)
    store = session.store()
    prefix = normalise_prefix(prefix)
    try:
        folders, objects, next_after = store.entries(bucket, prefix, after or None)
        settings = store.bucket_settings(bucket)
    except StoreError as exc:
        return page(request, "error.html", message=str(exc))

    # Sorting is over the page that was fetched, not the whole bucket: a
    # delimited listing is what keeps this fast, and re-reading a million
    # keys to order them would throw that away. The header says so.
    if sort not in ("name", "size", "date"):
        sort = "name"
    back = dir == "desc"
    key = {
        "name": lambda o: o["name"].lower(),
        "size": lambda o: o["size"],
        "date": lambda o: o["modified"].timestamp() if o["modified"] else 0,
    }[sort]
    objects = sorted(objects, key=key, reverse=back)
    shown = [{"prefix": f, "name": f[len(prefix):].rstrip("/")} for f in folders]
    if sort == "name":
        shown.sort(key=lambda f: f["name"].lower(), reverse=back)

    return page(
        request,
        "browse.html",
        nav="files",
        bucket=bucket,
        prefix=prefix,
        crumbs=_crumbs(bucket, prefix),
        folders=shown,
        objects=objects,
        next_after=next_after or "",
        sort=sort,
        dir=dir,
        settings=settings,
    )


@app.get("/files/{bucket}/search", response_class=HTMLResponse)
def files_search(request: Request, bucket: str, q: str = "", prefix: str = ""):
    session = current(request)
    if session is None:
        return need_login(request)
    prefix = normalise_prefix(prefix)
    hits: list = []
    capped = False
    term = q.strip()
    if term:
        try:
            hits, capped = session.store().search(bucket, term, prefix)
        except StoreError as exc:
            return page(request, "error.html", message=str(exc))
    return page(
        request,
        "search.html",
        nav="files",
        bucket=bucket,
        prefix=prefix,
        q=term,
        hits=hits,
        capped=capped,
        crumbs=_crumbs(bucket, prefix),
    )


@app.get("/files/{bucket}/share")
def files_share(request: Request, bucket: str, key: str, hours: int = 24):
    """A link to hand to somebody without an account, for a stated time."""
    session = current(request)
    if session is None:
        return JSONResponse({"error": "세션이 만료되었습니다."}, 403)
    hours = max(1, min(hours, 7 * 24))
    try:
        url = session.store().presign_get(
            bucket, key, _browser_host(request), download=False, minutes=hours * 60
        )
    except StoreError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    return JSONResponse({"url": url, "hours": hours})


@app.get("/files/{bucket}/preview")
def files_preview(request: Request, bucket: str, key: str):
    """Metadata plus an inline URL, so the page can show small files itself."""
    session = current(request)
    if session is None:
        return JSONResponse({"error": "세션이 만료되었습니다."}, 403)
    try:
        info = session.store().object_head(bucket, key)
        url = session.store().presign_get(
            bucket, key, _browser_host(request), download=False
        )
    except StoreError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    return JSONResponse(
        {
            "key": info["key"],
            "size": info["size"],
            "type": info["type"],
            "etag": info["etag"],
            "modified": info["modified"].isoformat() if info["modified"] else "",
            "url": url,
        }
    )


@app.post("/files/{bucket}/bulk")
def files_bulk(
    request: Request, bucket: str, csrf: str = Form(...), prefix: str = Form(""),
    action: str = Form(...), keys: list[str] = Form([]), target: str = Form(""),
    confirm: str = Form(""),
):
    session = current(request)
    if session is None or not check_csrf(request, csrf):
        return need_login(request)
    here = normalise_prefix(prefix)
    back = f"{BASE_PATH}/files/{quote(bucket)}?prefix={quote(here)}"
    picked = [k for k in keys if k]
    if not picked:
        session.flash = "고른 것이 없습니다."
        return RedirectResponse(back, status_code=303)
    store = session.store()
    try:
        if action == "delete":
            if confirm.strip() != str(len(picked)):
                session.flash = "지우려면 개수를 그대로 입력해 주세요. 아무것도 지우지 않았습니다."
                return RedirectResponse(back, status_code=303)
            gone = 0
            for key in picked:
                gone += (
                    store.delete_prefix(bucket, key)
                    if key.endswith("/")
                    else store.delete_object(bucket, key)
                )
            session.flash = f"{len(picked)}개를 지웠습니다 (파일 {gone:,}개)."
        elif action == "move":
            dest = normalise_prefix(target)
            moved = 0
            for key in picked:
                if key.endswith("/"):
                    leaf = key.rstrip("/").rsplit("/", 1)[-1]
                    moved += store.rename_prefix(bucket, key, dest + leaf + "/")
                else:
                    leaf = key.rsplit("/", 1)[-1]
                    store.move_object(bucket, key, dest + leaf)
                    moved += 1
            where = f"{bucket}/{dest}" if dest else bucket
            session.flash = f"파일 {moved:,}개를 {where} 로 옮겼습니다."
        else:
            session.flash = "알 수 없는 동작입니다."
    except StoreError as exc:
        session.flash = f"끝내지 못했습니다: {exc}"
    return RedirectResponse(back, status_code=303)


@app.get("/files/{bucket}/download")
def files_download(request: Request, bucket: str, key: str):
    session = current(request)
    if session is None:
        return need_login(request)
    try:
        url = session.store().presign_get(bucket, key, _browser_host(request))
    except StoreError as exc:
        return page(request, "error.html", message=str(exc))
    return RedirectResponse(url, status_code=303)


@app.post("/files/{bucket}/upload-url")
def files_upload_url(
    request: Request, bucket: str, csrf: str = Form(...),
    prefix: str = Form(""), name: str = Form(...),
):
    session = current(request)
    if session is None or not check_csrf(request, csrf):
        return JSONResponse({"error": "세션이 만료되었습니다. 새로고침해 주세요."}, 403)
    # A folder upload sends the path inside the folder, so the shape is kept.
    # Every segment is checked rather than trusting the browser: a crafted
    # name must not be able to climb out of the prefix it was aimed at.
    parts = [p.strip() for p in name.replace("\\", "/").split("/")]
    parts = [p for p in parts if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        return JSONResponse({"error": "파일 이름이 올바르지 않습니다."}, 400)
    key = normalise_prefix(prefix) + "/".join(parts)
    try:
        url = session.store().presign_put(bucket, key, _browser_host(request))
    except StoreError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    return JSONResponse({"url": url, "key": key})


@app.post("/files/{bucket}/folder")
def files_new_folder(
    request: Request, bucket: str, csrf: str = Form(...),
    prefix: str = Form(""), name: str = Form(...),
):
    session = current(request)
    if session is None or not check_csrf(request, csrf):
        return need_login(request)
    here = normalise_prefix(prefix)
    leaf = name.strip().strip("/")
    back = f"{BASE_PATH}/files/{quote(bucket)}?prefix={quote(here)}"
    if not leaf or "/" in leaf:
        session.flash = "폴더 이름에 '/'는 쓸 수 없습니다."
        return RedirectResponse(back, status_code=303)
    try:
        session.store().make_folder(bucket, here + leaf)
        session.flash = f"‘{leaf}’ 폴더를 만들었습니다."
    except StoreError as exc:
        session.flash = f"만들지 못했습니다: {exc}"
    return RedirectResponse(back, status_code=303)


@app.get("/files/{bucket}/stat")
def files_stat(request: Request, bucket: str, prefix: str):
    """How much a folder holds -- asked for just before offering to delete it.

    Counting walks every key, so it is deliberately not part of the listing:
    one folder at a time, only when somebody is about to destroy it.
    """
    session = current(request)
    if session is None:
        return JSONResponse({"error": "세션이 만료되었습니다."}, 403)
    try:
        count, size = session.store().folder_stats(bucket, normalise_prefix(prefix))
    except StoreError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    return JSONResponse({"objects": count, "bytes": size})


@app.post("/files/{bucket}/delete")
def files_delete(
    request: Request, bucket: str, csrf: str = Form(...), prefix: str = Form(""),
    target: str = Form(...), kind: str = Form("file"), confirm: str = Form(""),
):
    session = current(request)
    if session is None or not check_csrf(request, csrf):
        return need_login(request)
    here = normalise_prefix(prefix)
    back = f"{BASE_PATH}/files/{quote(bucket)}?prefix={quote(here)}"
    leaf = target.rstrip("/").rsplit("/", 1)[-1]
    # Deleting is the one thing here that cannot be undone -- versioning is off
    # on this deployment -- so the name has to be typed, not just clicked.
    if confirm.strip() != leaf:
        session.flash = "지우려면 이름을 똑같이 입력해 주세요. 아무것도 지우지 않았습니다."
        return RedirectResponse(back, status_code=303)
    try:
        if kind == "folder":
            n = session.store().delete_prefix(bucket, normalise_prefix(target))
            session.flash = f"‘{leaf}’ 폴더와 그 안의 파일 {n:,}개를 지웠습니다."
        else:
            session.store().delete_object(bucket, target)
            session.flash = f"‘{leaf}’ 를 지웠습니다."
    except StoreError as exc:
        session.flash = f"지우지 못했습니다: {exc}"
    return RedirectResponse(back, status_code=303)


@app.post("/files/{bucket}/rename")
def files_rename(
    request: Request, bucket: str, csrf: str = Form(...), prefix: str = Form(""),
    target: str = Form(...), kind: str = Form("file"), name: str = Form(...),
):
    session = current(request)
    if session is None or not check_csrf(request, csrf):
        return need_login(request)
    here = normalise_prefix(prefix)
    back = f"{BASE_PATH}/files/{quote(bucket)}?prefix={quote(here)}"
    leaf = name.strip().strip("/")
    if not leaf or "/" in leaf:
        session.flash = "이름에 '/'는 쓸 수 없습니다."
        return RedirectResponse(back, status_code=303)
    store = session.store()
    try:
        if kind == "folder":
            src = normalise_prefix(target)
            n = store.rename_prefix(bucket, src, here + leaf + "/")
            session.flash = f"폴더 이름을 ‘{leaf}’ 로 바꿨습니다. 파일 {n:,}개를 옮겼습니다."
        else:
            dst = here + leaf
            if store.object_exists(bucket, dst):
                session.flash = f"‘{leaf}’ 라는 파일이 이미 있습니다."
                return RedirectResponse(back, status_code=303)
            store.rename_object(bucket, target, dst)
            session.flash = f"이름을 ‘{leaf}’ 로 바꿨습니다."
    except StoreError as exc:
        session.flash = f"바꾸지 못했습니다: {exc}"
    return RedirectResponse(back, status_code=303)


@app.get("/files/{bucket}/grant", response_class=HTMLResponse)
def files_grant_form(request: Request, bucket: str, prefix: str = ""):
    session = current(request)
    if session is None:
        return need_login(request)
    store = session.store()
    prefix = normalise_prefix(prefix)
    try:
        users = store.users()
        groups = store.groups()
        holders = []
        for subject in list(groups) + list(users):
            spec = store.access_of(subject)
            level = _own_level(spec, bucket, prefix)
            via = spec.inherited_from(bucket, prefix)
            if level != NONE or via:
                holders.append(
                    {
                        "kind": subject.kind,
                        "name": subject.name,
                        "level": level if level != NONE else via.level,
                        "inherited": None if level != NONE else via.label,
                    }
                )
    except StoreError as exc:
        return page(request, "error.html", message=str(exc))
    return page(
        request,
        "grant.html",
        nav="files",
        bucket=bucket,
        prefix=prefix,
        crumbs=_crumbs(bucket, prefix),
        users=users,
        groups=groups,
        holders=holders,
    )


@app.post("/files/{bucket}/grant")
def files_grant(
    request: Request, bucket: str, csrf: str = Form(...), prefix: str = Form(""),
    subject: str = Form(...), level: str = Form(...),
):
    session = current(request)
    if session is None or not check_csrf(request, csrf):
        return need_login(request)
    here = normalise_prefix(prefix)
    kind, _, name = subject.partition(":")
    back = f"{BASE_PATH}/files/{quote(bucket)}/grant?prefix={quote(here)}"
    store = session.store()
    try:
        who = store.subject(kind, name)
        spec = store.access_of(who)
        kept = [g for g in spec.grants if not (g.bucket == bucket and g.prefix == here)]
        if level in (READ, WRITE):
            kept.append(Grant(bucket=bucket, prefix=here, level=level))
        store.save_access(who, AccessSpec(tuple(kept), spec.browsable))
        where = f"{bucket}/{here}" if here else bucket
        session.flash = (
            f"{name} 의 {where} 권한을 "
            + LEVEL_WORD.get(level, LEVEL_WORD[NONE])
            + " 로 바꿨습니다."
        )
    except (StoreError, PolicyError) as exc:
        session.flash = f"바꾸지 못했습니다: {exc}"
    return RedirectResponse(back, status_code=303)


# ── settings: usage, keys, and the policies this tool did not write ──────
@app.get("/settings", response_class=HTMLResponse)
def settings(request: Request, bucket: str = "", policy: str = ""):
    session = current(request)
    if session is None:
        return need_login(request)
    store = session.store()
    try:
        raw = store.usage()
        buckets = store.buckets()
        unmanaged = store.unmanaged_policies()
        doc = store.policy_doc(policy) if policy else None
        keys = []
        for u in store.users():
            for k in store.access_keys(u.name):
                keys.append({"user": u.name, **k})
    except StoreError as exc:
        return page(request, "error.html", message=str(exc))
    per = raw.get("bucketsUsageInfo", {}) or {}
    rows = sorted(
        (
            {
                "bucket": b,
                "size": (per.get(b) or {}).get("size", 0),
                "objects": (per.get(b) or {}).get("objectsCount", 0),
            }
            for b in buckets
        ),
        key=lambda r: -r["size"],
    )
    folders = []
    if bucket:
        try:
            for f in store.folders(bucket):
                count, size = store.folder_stats(bucket, f)
                folders.append({"prefix": f, "objects": count, "size": size})
        except StoreError as exc:
            return page(request, "error.html", message=str(exc))
        folders.sort(key=lambda r: -r["size"])
    return page(
        request,
        "settings.html",
        nav="settings",
        rows=rows,
        total=sum(r["size"] for r in rows),
        bucket=bucket,
        folders=folders,
        unmanaged=unmanaged,
        policy=policy,
        doc=json.dumps(doc, indent=2, ensure_ascii=False) if doc else "",
        keys=keys,
    )


@app.get("/usage", response_class=HTMLResponse)
def usage_moved(request: Request):
    return RedirectResponse(f"{BASE_PATH}/settings", status_code=307)


@app.get("/advanced", response_class=HTMLResponse)
def advanced_moved(request: Request):
    return RedirectResponse(f"{BASE_PATH}/settings", status_code=307)


@app.get("/people/{kind}/{name}/policy", response_class=HTMLResponse)
def policy_moved(request: Request, kind: str, name: str):
    return RedirectResponse(
        f"{BASE_PATH}/people/{kind}/{quote(name)}?tab=policy", status_code=307
    )


@app.get("/healthz")
def healthz() -> Response:
    return Response("ok", media_type="text/plain")
