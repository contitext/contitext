# Security

Report vulnerabilities privately through
[GitHub security advisories](https://github.com/contitext/contitext/security/advisories/new)
or email **support@contitext.org** with `Security` in the subject. Do not put
tokens, database dumps or project content in public issues.

- Tokens are stored only as SHA-256 digests on the server and as mode-600 files
  on clients. Every request checks the token, its scope, its project limits, its
  expiry and the caller's role in the project.
- Give agents `context` tokens only. `manage` and `admin` tokens are for people
  and for the server operator.
- Context is stored as written. It is not encrypted at rest and not redacted.
  Do not record secrets.
- Run the server behind HTTPS outside localhost. Whoever has the database or the
  server's host has everything.

Security fixes go into the latest minor release.
