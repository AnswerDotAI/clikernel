"""Sign in through a browser and save a Solveit session cookie for gateway clients.

Run `solveit-login` and finish signing in in the browser. The command saves the signed `_solveit` cookie value to `$XDG_CONFIG_HOME/solveit/session` (`~/.config/solveit/session`) for use as `token_file` in `~/.config/clikernel/gateways.toml`:

```toml
[gateways.solveit]
url = "https://<your-instance>.solve.it.com/rusty"
token_file = "~/.config/solveit/session"
```

Raises `TimeoutError` if sign-in does not complete within 10 minutes and `RuntimeError` if Solveit does not return a `_solveit` cookie.
"""
# - order: 5
# - title: Solveit browser login

from pathlib import Path
import httpx, secrets, time, webbrowser

from fastcore.script import call_parse
from fastcore.xdg import xdg_config_home
from fastcore.xtras import atomic_save

__all__ = ['main']


@call_parse
def main(
    server:str='https://solve.it.com', # Solveit login server URL
    output:Path=None,                  # Session file path (defaults to `$XDG_CONFIG_HOME/solveit/session`)
) -> None:
    "Open a browser sign-in flow for Solveit and save the `_solveit` session cookie to `output`."
    output = output.expanduser() if output else xdg_config_home()/'solveit'/'session'
    data = {'paircode': secrets.token_urlsafe(32)}
    with httpx.Client(base_url=server.rstrip('/'), headers={'Accept': 'application/json'}) as client:
        deadline = time.monotonic() + 600
        url = client.post('/cli_login', data=data).raise_for_status().text
        print(f'Finish signing in at {url}')
        webbrowser.open(url)
        while time.monotonic() < deadline:
            if client.post('/cli_token', data=data).raise_for_status().status_code != 204: break
            time.sleep(1)
        else: raise TimeoutError('Solveit login expired; run solveit-login again')
        token = client.cookies.get('_solveit')
        if not token: raise RuntimeError('Solveit did not return a session cookie')
    with atomic_save(output, mode='w') as f: f.write(token)
    print(f'Saved Solveit session to {output}')
