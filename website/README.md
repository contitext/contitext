# Public homepage

A buildless English introduction to Contitext Core for `contitext.com`.
The page describes project continuity, illustrates a handoff, and links to the
public getting-started, self-hosting and two-agent guides. The Atlas example is
fictional. It does not connect to a running service.

The site is plain HTML and CSS with a local SVG icon and system fonts. It has no
JavaScript, third-party requests, analytics, cookies, account forms or backend.
The content describes existing Core functionality and does not announce an
unreleased version. Source and assets follow the repository's Apache-2.0 license.

## Preview

Open `public/index.html` directly, or run from the repository root:

```sh
python3 -m http.server 4176 --bind 127.0.0.1 --directory website/public
```

Open `http://127.0.0.1:4176/`. This is a local preview server, not production
hosting. No dependency installation, build, database or credential is required.

## Hosting contract

Serve only `website/public/` as the document root. Never expose the repository
root, environment files or an application data directory. A static host must
serve the files with their correct MIME types, return HTTP 404 for missing
paths, and may use `404.html` as its error document. Disable directory listing.
Terminate HTTPS at the host or reverse proxy and serve the canonical apex domain.
The operator chooses domain routing, cache policy and deployment separately.

Suggested response headers:

```text
Content-Security-Policy: default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
```

Before publishing, review the page at desktop and narrow mobile widths, check
keyboard focus and links, and confirm the real host serves assets and missing
paths correctly. This source change does not deploy the site or alter DNS,
redirects, package versions, service routes or running Core instances.
