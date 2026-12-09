# Contributing

Use English in code, commits, issues and documentation. Use synthetic names and
data in tests; keep credentials, hostnames and real project content out of the
repository.

Work on a short branch and open a pull request against `main`, with tests for
behavior changes. Pull requests are squash-merged.

```sh
python -m venv .venv && .venv/bin/pip install -e ".[test]"
docker run -d --name contitext-test -p 55439:5432 -e POSTGRES_USER=contitext \
  -e POSTGRES_PASSWORD=test-only -e POSTGRES_DB=contitext_test postgres:18
.venv/bin/python -m pytest
```

Tests use `CONTITEXT_TEST_DATABASE_URL` (default
`postgresql+psycopg://contitext:test-only@127.0.0.1:55439/contitext_test`).
