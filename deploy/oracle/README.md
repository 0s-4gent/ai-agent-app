# Oracle Cloud Infrastructure Always Free deployment

These files prepare AuraAI for a small OCI VM. They are templates, not a claim that an OCI deployment has already run. Docker is not installed in the preparation sandbox, so the container build remains to be verified on the target VM.

## 1. Check the OCI allowance

Create Always Free resources in your tenancy's **home region** and check the current quotas in the OCI Console. Oracle's [Always Free Resources documentation](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) currently describes:

- `VM.Standard.A1.Flex` Arm compute with a tenancy-wide allowance of 1,500 OCPU hours and 9,000 GB-hours per month, equivalent to 2 OCPUs and 12 GB of memory. The allowance can be divided between instances; capacity and account eligibility still apply.
- Always Free-eligible images, including Ubuntu and Oracle Linux. Choose an Arm64 image for an A1 Flex VM.
- A minimum 47 GB boot volume for these instances and a 200 GB total Always Free block-volume allowance, shared with other resources.
- Oracle may reclaim idle Always Free compute instances. Keep the service and monitoring simple, and do not treat the VM as a guaranteed always-on SLA.

A small web app can use a modest portion of the Arm allowance. **Do not download or run a multi-GB model on this VM.** Use an already configured real provider route, a separate model server, or local hardware for inference. Oracle's [compute shape reference](https://docs.oracle.com/en-us/iaas/Content/Compute/References/computeshapes.htm) explains flexible shapes and Arm OCPU units.

## 2. Network and DNS

1. Use a public subnet with a route from `0.0.0.0/0` to an internet gateway.
2. Point your DNS A record (and AAAA record, if used) to the VM.
3. In the subnet security list/NSG, allow stateful inbound TCP **443** from `0.0.0.0/0` for Caddy HTTPS. Allow TCP **80** only if you need the ACME HTTP challenge/redirect.
4. Restrict SSH (TCP 22) to your own IP address where possible.
5. **Do not expose TCP 8000 publicly.** The systemd service below listens only on `127.0.0.1`; Caddy is the public HTTPS entry point. Oracle's [public subnet scenario](https://docs.oracle.com/en-us/iaas/Content/Network/Tasks/scenarioa.htm) describes the required security-list and route rules.

## 3. Prepare the VM (non-Docker/systemd option)

Use a dedicated user and a persistent project directory such as `/opt/auraai`. Clone or copy the repository there, **excluding** any local `.env`, `.venv`, and `backend/data` contents. Python 3.12 or newer is required.

After cloning or copying the repository into `/opt/auraai`, run these commands. Skip the `useradd` command if the dedicated user already exists:

```sh
sudo useradd --system --home-dir /opt/auraai --shell /usr/sbin/nologin auraai
sudo chown -R auraai:auraai /opt/auraai
sudo -u auraai python3 -m venv /opt/auraai/.venv
sudo -u auraai /opt/auraai/.venv/bin/pip install -r /opt/auraai/backend/requirements.txt
sudo -u auraai cp /opt/auraai/deploy/oracle/.env.production.example /opt/auraai/.env
sudo -u auraai mkdir -p /opt/auraai/backend/data
sudo install -m 0644 /opt/auraai/deploy/oracle/auraai.service /etc/systemd/system/auraai.service
```

Edit `/opt/auraai/.env` as a privileged user with permission to read it:

- Set `PUBLIC_BASE_URL` to the exact HTTPS origin, for example `https://auraai.example.com` (no trailing slash).
- Generate and set `SECRET_KEY` with `openssl rand -hex 32`.
- Keep `ENABLE_DEV_LOGIN=false` for the public deployment. Configure real Google OAuth before expecting users to sign in; otherwise there is no public login path.
- Add only the model/provider and plugin credentials you intend to use. Do not copy Arena connector credentials into this file.
- Ensure the `auraai` user can write `/opt/auraai/backend/data` and `/opt/auraai/backend/data/.secret_key` if you rely on the generated development secret. A production `SECRET_KEY` is preferred.

Install Caddy using the [official Caddy installation instructions](https://caddyserver.com/docs/getting-started/install) for the VM's operating system. Then install the proxy configuration and enable both services:

```sh
sudo cp /opt/auraai/deploy/oracle/Caddyfile /etc/caddy/Caddyfile
# Replace auraai.example.com in /etc/caddy/Caddyfile with your real DNS name.
sudo systemctl daemon-reload
sudo systemctl enable --now auraai
sudo systemctl reload caddy
```

The service runs Uvicorn on `127.0.0.1:8000`; Caddy terminates HTTPS and proxies requests, including WebSocket upgrade requests, to that port. The `EnvironmentFile` uses systemd syntax, so keep values simple and quote values containing spaces or special characters.

## 4. Docker option

The root `Dockerfile` uses the official multi-architecture Python 3.12 slim image and the included Compose file persists `/data`. On an Arm VM, build for the VM's architecture (normally `linux/arm64`) and use the production environment values above. Docker was unavailable during preparation, so this path still needs a real build test.

The Compose file publishes the app on `127.0.0.1:8000` by default. Set `AURAAI_BIND_ADDRESS=0.0.0.0` only when you intentionally need direct container-port access; otherwise put Caddy or another HTTPS proxy in front of it. Do not put real credentials in the image or in a committed `.env` file.

```sh
docker compose --env-file .env up --build -d
docker compose ps
docker compose logs --tail=100
```

For Docker, use `DATA_DIR=/data` (the supplied Compose file sets this) and back up the `auraai-data` volume. The systemd option instead uses `/opt/auraai/backend/data`.

## 5. Verify before relying on it

```sh
curl -fsS http://127.0.0.1:8000/api/health
curl -fsS https://auraai.example.com/api/health
systemctl status auraai --no-pager
journalctl -u auraai -n 50 --no-pager
```

Then test, one at a time:

1. Real Google sign-in and the two registered OAuth callback URLs.
2. One real provider test and one streamed chat; confirm the response is labelled with its actual route.
3. One plugin connection and a read-only request. External writes still require explicit approval.
4. Browser microphone input, `en-IN` speech output, and an in-app call. This is not a PSTN/phone-number call.
5. A VM reboot and another health check to verify SQLite and profile persistence.

The offline demo remains explicitly labelled and is not evidence of a live model result. External-service success must come from the actual provider/API response, never from a simulated success message.
