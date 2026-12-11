## Zusammenfassung

<!-- Was ändert sich und warum? -->

## Verifikation

Nicht Ausgeführtes bleibt offen und wird begründet, nicht abgehakt.

- [ ] `make verify` grün
- [ ] `make image`, danach `docker run --rm wattpilot-mqtt-bridge --version`
- [ ] Test-Stack (`docker-compose.test.yml`): Topics erscheinen, im Read-only-Modus kein `securedMsg` an der Wallbox
- [ ] CI grün: `prepare`, `build` (amd64 und arm64), `runner / dclint`
- [ ] Keine Zugangsdaten im Diff (`secrets/`, `.env` nicht committet)
