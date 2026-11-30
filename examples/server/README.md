# Demo reCAPTCHA Server

This folder holds the local server used to demo an integration with reCAPTCHA
Enterprise Mobile and a local running server.

## Install dependencies

The server requires Python 3.11 or newer. To install its dependencies, run:

```bash
pip3 install -r requirements.txt
```

## How to use it

Configure your Google Cloud project number, API key, and reCAPTCHA Enterprise
site key before starting the server. You can set them via environment variables:

```bash
export CLOUD_PROJECT_NUMBER="your-cloud-project-number"
export API_KEY="your-api-key"
export RECAPTCHA_SITE_KEY="your-site-key"
python3 main.py
```

Alternatively, update the `CLOUD_PROJECT_NUMBER`, `API_KEY`, and `SITE_KEY`
constants in `main.py` directly for local testing.

> **Security note:** `SITE_KEY` must match the site key configured in the mobile
> demo app and is always enforced server-side. Any `siteKey` field sent by the
> client in the request body is ignored.

## Run unit tests

```bash
python3 -m unittest discover -v
```
