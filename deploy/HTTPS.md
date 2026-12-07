# Browser access over HTTPS

The existing private service stays at `127.0.0.1:8091`. A new Nginx virtual host will serve `https://ai.cadacrew.fun` with the application's existing single-user login. The current publication and verification status is recorded in [PR #3](https://github.com/Prithvi7007/crew-ai/pull/3) and the VPS HTTPS report.

## Exact DNS change

Add `A ai.cadacrew.fun → 177.7.44.189`, TTL 300, using `overwrite: false`. The domain is active on Hostinger nameservers `aurora.dns-parking.com` and `nebula.dns-parking.com`; at preparation the zone had no `ai` record. Preserve the apex, `www`, `career`, `llm`, `send`, `rsend`, and `resend._domainkey` records. The latest DNS snapshot before preparation is `201322672` (2026-12-02).

The payload passed Hostinger's DNS validation. Apply it only after explicit publication approval and read back the zone afterward.

## VPS publication

```sh
python3 deploy/publish_https.py --domain ai.cadacrew.fun --expected-ip 177.7.44.189 --revision fbc9db8d7e13eadc23b68769365e82c8429f5ec7
```

Review and approve the exact prepared root bridge command before running it. The script requires existing working Nginx, Certbot, one production ACME account, and the private app with its root-readable credentials. Missing prerequisites stop publication for inspection; it does not install packages or register new ACME accounts.

Publication creates only `/etc/nginx/sites-available/crew-ai-https`, its enabled symlink, an ACME webroot at `/var/lib/crew-ai-acme`, and a certificate for the new hostname. It checks active configuration for conflicts and refuses existing site/certificate paths. During certificate issuance, HTTP serves only ACME challenges and a 404 for other paths. After issuance, HTTP redirects to HTTPS, and HTTPS proxies the authenticated app. Proxy buffering is disabled for streamed responses; canonical host and HTTPS forwarding preserve origin protection.

The app, its credentials, its database, and the existing Open WebUI route are not changed or restarted. Nginx configuration is tested before each graceful reload. Certbot reuses the existing account and stores the webroot plus a Nginx deploy hook for subsequent renewals; existing renewal scheduling is not modified.

Live web checks require trusted TLS, a 401 for unauthenticated API access, matching authenticated build identity, and workspace HTML. When Ollama is available, additional checks verify installed models, a real same-origin streamed answer, and matching saved history; one HTTPS connection-test conversation is added. An offline or busy model is recorded separately and does not remove healthy website access. Host proxies and all API redirects are rejected so credentials go directly to the intended server and cannot be redirected to another origin or plain HTTP. Site replacement is atomic and refuses unexpected concurrent edits. Evidence is written to `/opt/crew-ai/https-report.json`, with no password values.

Nginx reload returns before new workers necessarily serve the updated route. Verification therefore polls an unauthenticated request for trusted TLS and the expected 401 within a bounded readiness window before sending credentials. TLS validation and redirect rejection remain enabled on every attempt. A persistent wrong certificate or response still fails publication and triggers scoped rollback.

If publication fails, the script attempts to remove only its new enabled route and matching site file, then tests/reloads Nginx and records whether rollback succeeded. The private app is preserved. New DNS and certificate/ACME artifacts may remain for inspection; the script does not delete certificates or unrelated records.

### Recover after certificate issuance

If the new route was rolled back after a certificate was issued, inspect the rollback report, certificate, and active routing first. Add `--reuse-existing-certificate` to the publication command after approving the exact recovery command. Recovery requires the existing certificate/key, an exact matching DNS SAN, and at least one day of remaining certificate validity. It still refuses existing site paths or hostname conflicts, validates the private app and DNS, tests the certificate/key through Nginx, and performs the same live readiness and application checks. It activates only the new route, without another certificate request or DNS change.

## Verification scope

Tests cover hostname injection, existing-site protection, HTTP-phase isolation, streaming proxy directives, forwarded HTTPS/origin behavior, credential proxy isolation, bounded reload readiness, certificate recovery, scoped route rollback, and real Nginx configuration parsing in CI. They do not prove that DNS or live HTTPS publication has happened.

Primary references: [Certbot webroot and deploy hooks](https://eff-certbot.readthedocs.io/en/stable/using.html), [Nginx proxy buffering and forwarding](https://nginx.org/en/docs/http/ngx_http_proxy_module.html).
