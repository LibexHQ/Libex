# Egress: proxy and VPN

Four stacks talk to Audible: the API, seeder, backfill, and refresh. Each takes an outbound proxy.

For the API it is recommended, not required. With `AUDIBLE_PROXY_URL` blank the API calls Audible directly and logs that at startup, and the choice is yours. A proxy, ideally a VPN, means Audible never sees the address your API answers on.

The seeder, backfill, and refresh stacks are different. `SEEDER_PROXY_URL`, `BACKFILL_PROXY_URL`, and `REFRESH_PROXY_URL` each fail that stack's deploy if left blank, naming the missing variable, rather than starting a container that would send sustained, unattended traffic out unproxied.

Only Audible requests are routed through a proxy. Serving, the database, and logging are unaffected. The backup stack has no proxy; it never talks to Audible.

## Supplying a proxy

Any `http://` or `https://` CONNECT-capable proxy works. Each of the four stacks ships an example VPN container (`qmcgaw/gluetun`, WireGuard, pinned to its `v3` release line) as a working default, not as the only option. Three ways to supply one:

- **Use the bundled example container.** Recommended. Set that stack's `*_VPN_PROVIDER` to your provider's name and fill in its keys, and gluetun picks a server from the provider's pool; `*_VPN_SERVER_COUNTRIES` narrows it. For a provider gluetun doesn't support, leave the provider blank and fill in that stack's six `*_WG_*` values from your provider's WireGuard config for one pinned server. [`.env.example`](https://github.com/LibexHQ/Libex/blob/main/.env.example) has the details for both.
- **Run your own VPN container in the same stack** and point the proxy variable at it, in place of the bundled one.
- **Run a separate VPN stack** and join its container to that stack's egress network (`libex-egress`, `libex-seeder-egress`, `libex-backfill-egress`, or `libex-refresh-egress`) as `external: true`, deployed after the stack that creates that network.

Each egress network is created only by its own stack's compose file, which is why the API stack deploys first: it creates `libex-db` and `libex-egress`. A hand-made network with the same name is rejected ("incorrect label com.docker.compose.network"). Remove it with `docker network rm <name>` and redeploy the stack that's supposed to own it.

## The bundled example container's variables

Each stack's container reads the same eight variables under its own prefix:

| Stack | Container | Prefix | Proxy URL with the bundled container |
|---|---|---|---|
| API | `libex-vpn` | `API_` | `http://libex-vpn:8888` |
| Seeder | `libex-seeder-vpn` | `SEEDER_` | `http://libex-seeder-vpn:8888` |
| Backfill | `libex-backfill-vpn` | `BACKFILL_` | `http://libex-backfill-vpn:8888` |
| Refresh | `libex-refresh-vpn` | `REFRESH_` | `http://libex-refresh-vpn:8888` |

| Variable (after the prefix) | Default | Description |
|---|---|---|
| `VPN_PROVIDER` | blank (runs gluetun's `custom` provider) | Your provider's name as gluetun spells it. Blank means a single pinned server, set with the `WG_*` values |
| `VPN_SERVER_COUNTRIES` | blank (every server the provider has) | Comma-separated countries in gluetun's spelling, to narrow the pool. Keep it blank with the `custom` provider; gluetun refuses to start with it set |
| `WG_PRIVATE_KEY` | blank | Your WireGuard private key |
| `WG_ADDRESS` | blank | The address your provider assigned you |
| `WG_ENDPOINT_IP` | blank | Pinned server's IP address (not a hostname). Only for the `custom` provider |
| `WG_ENDPOINT_PORT` | blank | Pinned server's port. No default, and required with `custom`. Leave blank with a provider pool |
| `WG_PUBLIC_KEY` | blank | Pinned server's public key. Only for the `custom` provider |
| `WG_PRESHARED_KEY` | blank | Optional. Leave blank if your provider issues none |

With a provider pool, leave `WG_ENDPOINT_IP`, `WG_ENDPOINT_PORT` and `WG_PUBLIC_KEY` blank: an endpoint IP pins the container back to that one server, and some providers refuse to start with an endpoint port.

Left blank, the container exits and restarts in a loop, and a Libex container whose proxy points at it has no exit to use. Its Audible requests fail rather than go out directly. If you are bringing your own VPN, or running the API with `AUDIBLE_PROXY_URL` blank, remove the container's service from that stack's compose file and leave its values blank.

## Bringing your own VPN

1. It must be an HTTP(S) CONNECT proxy. SOCKS, and anything else, make the app refuse to start rather than send traffic unproxied.
2. It needs its own kill switch. A plain tinyproxy/privoxy/squid container falls back to the open internet the moment its VPN connection drops, unless it shares the VPN container's network stack (`network_mode: service:<vpn>`). Verify the exit IP once it's up.
3. Percent-encode any `user:pass@` credentials in the proxy URL, and never paste `docker inspect` or `compose config` output anywhere public. Both print the URL, credentials included, in plain text.
4. Never publish the proxy's port, and never attach the VPN container to `libex-db` or to the stack's `default` network. Egress only.
5. Use a separate exit per stack. The hostname checks (`seeder`, `backfill`, `refresh`) only look at the proxy URL's name, not where it actually connects, so nothing technically stops two stacks sharing an exit, but sharing one defeats the point of separating them. Server pools over the same countries can land two stacks on the same server, so give each stack its own key and, ideally, its own countries.
6. Only trusted containers belong on an egress network. If you run gluetun yourself, stay on `v3.40` or later and never set `HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE` to `{"auth":"none"}`.
7. No TLS-intercepting proxy. Libex validates Audible's certificate itself, and a proxy that intercepts TLS breaks that.
8. Whatever VPN you use, its operator can see which regional Audible host each stack calls, when, and how much data crosses each connection. The path, ASIN, and search terms travel over that same link, but encrypted, so the operator can't read them.
