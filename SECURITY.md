# Security

## Report a fault

Tell Jidai Labs privately. Do not open a public issue.

- On GitHub: this repository's **Security** tab, **Report a vulnerability**.
- Or write to info@labsjidai.com.

You get an answer within three working days. Say which version you have and how to see the
fault. Send no real report key, pairing file or company data; if a key has been shown to
somebody, revoke it in Jay and make a new one.

A fault is mended in the newest release.

## What the package promises

The report key is sent only in the `Authorization` header, only over https (or to this machine
itself), is not carried across a redirect, and is in no file, log line, `repr` or exception text
of the package.

A paired machine's private key is in a file in the state folder that only your user can read
(folder 0700, file 0600; a file others can open is refused). Windows has no such modes: your
profile folder guards it. The ten-minute token is kept in memory alone; the tokens of a sign-in
are neither written nor printed.

A lost laptop or server: close the machine in Jay first, then see
[Take a pairing off a machine](docs/pairing.md#take-a-pairing-off-a-machine).
