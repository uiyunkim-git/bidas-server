# BIDAS access manager

Folder-level permissions for the BIDAS object store, for people who should
never have to read a policy document.

Pick a person, tick folders, press save. The screen writes a MinIO policy
underneath, attaches it, and shows what changed before anything is applied.
The generic MinIO console at `/admin/` stays exactly where it was for
everything this does not cover.

```
사람 고르기  →  버킷·폴더 표에서 없음 / 읽기 / 읽기+쓰기  →  미리보기 → 저장
                                    │
                                    └── bidas-auto-user-<name> 정책 생성·교체·연결
```

## Why it exists

The console can only express a permission as a policy document, and a policy
document has no idea what a folder is. Written by hand, the two mistakes are
almost guaranteed, and both were sitting in the live deployment:

- An unconditioned `s3:ListBucket` next to a single-folder `GetObject`. The
  holder downloads one folder but can list every file name in the bucket.
- A missing `*` on a resource ARN, so the grant silently covers nothing.

A generator does not make either mistake twice.

## The model

One row of the grid is a **grant**: a level (`read` or `write`) on a bucket, or
on a folder inside it. `app/policy.py` turns a set of grants into a document
and reads one back, so the grid always shows what MinIO is actually enforcing —
there is no database, and nothing to drift.

| Grid | Policy |
| --- | --- |
| 읽기 on a folder | `ListBucket` conditioned on `s3:prefix`, `GetObject` on `bucket/folder/*` |
| 읽기+쓰기 on a folder | the above plus `PutObject`, `DeleteObject`, `AbortMultipartUpload`, `ListMultipartUploadParts` |
| 읽기 on a bucket | unconditioned `ListBucket`, `GetObject` on `bucket/*` |
| 폴더 이름 공개 (고급 토글) | unconditioned `ListBucket` with the object grants left alone |

Bucket visibility is scoped to the buckets a person has a grant in, so
`rclone lsd bidas:` never names a bucket they cannot touch.

## Three things MinIO does that the generator has to know

All three were measured against `RELEASE.2025-09-07`, not read in a manual.
`admin/tests/test_policy.py` pins each one.

1. **`""` must never appear in an `s3:prefix` condition.** With it, a recursive
   listing returns every key in the bucket and the folder boundary is gone.
2. **Leaving it out means listing the bucket root is refused** --
   `rclone lsd bidas:<bucket>`, and `mc ls` the same way. Both send
   `HEAD /<bucket>/` first, and HeadBucket carries no prefix key to match on.
   There is no setting that gives a browsable bucket root *and* keeps the other
   file names hidden — which is why the browse toggle is a deliberate choice
   with the trade spelled out on screen, defaulting to off.
3. **`s3:prefix` cannot be attached to `s3:ListBucketMultipartUploads`.** MinIO
   refuses to create the policy at all. The action is simply not emitted;
   multipart uploads work without it (checked at 114 MiB).

A fourth, on the client side: **rclone calls `CreateBucket` before every
upload** and a folder grant carries no `s3:CreateBucket`, so a contributor must
set `no_check_bucket true` — which `/upload.html` already tells them to do. The
screens repeat it next to the upload commands.

## Running it

```bash
docker compose -f docker-compose.test.yml --env-file test/.env.test up -d --build
test/seed.sh          # buckets and folders shaped like the real ones
test/run-tests.sh     # every grant shape, against mc + rclone + boto3
test/shots.sh         # screenshots, desktop and phone
```

See [`../test/README.md`](../test/README.md).

Unit tests for the translation alone, no server needed:

```bash
pip install pytest minio && python -m pytest admin/tests -q
```

## Configuration

| Variable | Meaning |
| --- | --- |
| `MINIO_ENDPOINT` | `host:port` of the MinIO API, from inside the network |
| `MINIO_SECURE` | `true` if that endpoint is HTTPS |
| `ADMIN_BASE_PATH` | public path prefix, e.g. `/manage` — the proxy strips it, the app writes it back into every link |
| `S3_PUBLIC_ENDPOINT` | the address printed in the `rclone` commands people are handed |
| `ADMIN_SITE_NAME` | title in the sidebar |
| `ADMIN_IDLE_TIMEOUT` | seconds a sign-in survives without use, default 28800 |

## Sign-in

Operators sign in with their own MinIO administrator account. The app keeps
those credentials in memory for the session and writes nothing to disk, so a
restart signs everyone out and there is no secret in the image or the compose
file. Behind the proxy it inherits the same network restriction as `/admin/`
(`BIDAS_ADMIN_ALLOW`, `143.248.0.0/16` by default).

Access keys are issued with `targetUser` set, so a key carries the researcher's
own folder grants — not the rights of whoever pressed the button.

## A person's own password

`/admin/password` needs no sign-in. Someone types their account name, current
password and a new one; the app calls MinIO's AddUser **signed with that
person's own current password** — what `mc admin user add <self-alias> <self>
<new>` does. MinIO allows that without any admin permission, so the page holds
no keys of its own, cannot touch anybody else, and leaves policies and groups
as they were. It sits under `/admin/` only because that is what the proxy
routes here, and so has the same KAIST-only network rule as the console.

Why not the console's own "Change Password"? It does the same call, but greys
the button out for anyone without `admin:CreateUser` — every ordinary user.

What MinIO refuses, and what the page then says:
- an access key issued under a user (not the account itself);
- an account with no policy attached at all (refused everything, this too);
- five wrong current passwords for one name in 15 minutes close the page to
  that name for the rest of the window (counted per name: behind two proxies
  the address is the proxy's). The S3 API is not affected.

## The file explorer

`/files` lists every bucket; `/files/{bucket}?prefix=` is one delimited level
of one bucket. Listing, renaming and deleting are metadata calls and happen
here. Reads and writes do not: the app signs a presigned URL and hands the
browser a **relative** path.

That works because the proxy routes any request carrying `X-Amz-Signature`
to MinIO, whatever the path — so a presigned URL is same-origin with this
page. No CORS, no second hostname, and the bytes never enter this process.

Two details that are easy to get wrong:

- SigV4 covers the `Host` header, so the URL has to be signed for the name in
  the browser's address bar, not the one this process reaches MinIO by. The
  signer is built per incoming `Host` (`_browser_host`).
- SigV4 does **not** cover the scheme, which is why handing the browser a path
  and letting it supply `https` is safe — and avoids guessing whether the
  outer proxy terminated TLS.
- `presigned_get_object` asks the server for the bucket's region unless it is
  told one. Over the signing host that is a socket this process may not be
  able to open, so the region is resolved once over the working connection
  and cached.
