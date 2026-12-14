# Where the access manager's design tokens come from

`/manage/` is meant to read as another section of the MinIO console next door
at `/minio/`, so its colours, type and control dimensions were measured off the
running console rather than guessed:

    sidebar      #06274E          page         #EEEEEE
    primary btn  #07193E, r3, h39 card border  #C3C3C3
    type         "Inter", sans-serif, 14px     mono  source-code-pro, …

The console declares Inter without shipping a font file, so `admin/app/static/
app.css` declares the same stack: on any given machine both screens fall back
together and match.

Re-run this after a MinIO upgrade to check the console has not moved:

    . ./test/.env.test
    docker build -q -t bidas-console-shots:local ./test/shots/console
    docker run --rm --network bidas-test_bidas \
        -e MINIO_ROOT_USER="$MINIO_ROOT_USER" \
        -e MINIO_ROOT_PASSWORD="$MINIO_ROOT_PASSWORD" \
        -v "$PWD/test/out/console:/out" bidas-console-shots:local

It writes screenshots to `test/out/console/` and prints the computed styles of
the body, sidebar, primary button, table header and card.
