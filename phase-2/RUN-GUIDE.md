# Phase 2 run guide (my notes for running the lab on Windows)

The handout's commands are Bash, so I run everything from a **WSL2 Ubuntu** terminal with **Docker Desktop** (WSL integration on). The browser test uses a normal Windows browser, because the WSL2 ports on `127.0.0.1` are reachable from Windows.

## 0. Tools (one time)

In Docker Desktop: Settings → Resources → WSL integration → enable for Ubuntu. Give Docker at least 4 GB RAM.

In the WSL Ubuntu terminal:

```bash
docker version && docker compose version          # Engine + Compose v2 (BuildKit included)
aws --version                                     # need AWS CLI v2 (>= 2.13 for endpoint_url in profile)
kubectl version --client                          # need v1.32.x
openssl version
```

If something is missing:

```bash
# AWS CLI v2
curl -sSLo awscliv2.zip https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip
unzip -q awscliv2.zip && sudo ./aws/install && rm -rf aws awscliv2.zip
# kubectl v1.32
curl -sSLO https://dl.k8s.io/release/v1.32.12/bin/linux/amd64/kubectl
sudo install -m 0755 kubectl /usr/local/bin/kubectl && rm kubectl
```

Keep ports 14566, 16550 and 18080 free.

## 1. Get the repo into WSL

Clone the repo inside the WSL file system (not under `/mnt/c`, which is slow and breaks file permissions for `umask 077`):

```bash
cd ~ && git clone <my repo URL> nightshift && cd nightshift/phase-2/starter
```

## 2. Follow the handout exactly

Run the handout sections in order from `phase-2/starter`. The `CHOOSE_` values in `tasks/` are already filled, so in sections 2, 3.1 and 3.2 just run the commands.

Before each action, check the prediction already written in `EVIDENCE.md`, then **replace each `…` with what I actually see**. Only real output goes in.

Short checklist (all commands are in the handout):

1. 1.1 Floci up → note `healthy` and `127.0.0.1:14566`.
2. 1.2 lab terminal setup (repeat in every new terminal).
3. 1.3 AWS profile → note `museum-local`, endpoint, `UserPools: []`.
4. 1.4 cluster → note `ACTIVE`. If two networks are attached, disconnect `bridge` and restart. Port must be `127.0.0.1:16550`.
5. 1.5 kubeconfig → note context, API address, `ok`, node `Ready`.
6. 1.6 floci Service + EndpointSlice → note IP and port 4566.
7. 1.7 build/import images → note `museum-catalogue:v1`, `v2`, `museum-gate:v7.9.0` in `crictl images`.
8. 2 `kubectl apply -f tasks/catalogue.yaml` → note image, ClusterIP, labels/selector, two endpoint IPs = two Pod IPs.
9. 3.1 pool + guest → note `InviteOnly: true`, status `CONFIRMED`, made ready by `admin-set-user-password --permanent`.
10. 3.2 client → note grant `code`, scopes `openid email`, callback.
11. 3.3 gate → note gate Ready, both Services `ClusterIP`.
12. 3.4 port-forward + browser test (see below).
13. 4.1 publish v2, 4.2 roll back (second terminal, repeat 1.2 first).
14. 5 teardown → note empty cluster list, no containers or volumes, then `rm -r .lab`.

## 3. Browser test tips

- Use Chrome or Edge. Make a **new empty profile** (or a guest window) for the signed-in tests, and a **second empty profile** for anonymous checks.
- DevTools (F12) → Network → tick **Preserve log** and **Disable cache**.
- Paste `http://127.0.0.1:18080/objects/field-card.pdf`.
- For each request write down only the **path and status** (for example `GET /objects/field-card.pdf → 302`, `GET /cognito-idp/oauth2/authorize → 200`). Do **not** copy query strings, `code=`, `state=`, cookies or tokens into the evidence or screenshots.
- To see headers for the PDF: click the `field-card.pdf` request → Headers → Response headers → `Content-Type`, `X-Catalogue-Release`.

## 4. Keep secrets out of Git

`.lab/` is in `.gitignore`. Before every commit:

```bash
git status --short           # nothing under phase-2/starter/.lab must appear
git diff --cached | grep -iE 'secret|password|token|cookie|code=' || echo 'clean'
```

## 5. Hand-in

After the run, commit the filled `EVIDENCE.md` and push. Then either submit the commit link, or make the ZIP (with `.git`, without `.lab`):

```bash
cd ~/nightshift
zip -r ../nightshift-submission.zip . -x 'phase-2/starter/.lab/*'
```
