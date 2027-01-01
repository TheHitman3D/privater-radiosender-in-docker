# Privatradio

Ein eigener Radiosender in einem Docker-Container: läuft rund um die Uhr aus einem Musikpool, mit
Ansagen, Werbeblöcken, geschützter Hörerseite und Verwaltung im Browser.

## Starten

```bash
cp .env.example .env        # ADMIN_PASSWORD eintragen (oder leer lassen, dann wird eines erzeugt)
docker compose up -d --build
docker compose logs radio   # zeigt das erzeugte Admin-Passwort
```

- Radio hören: <http://localhost:8080>
- Verwaltung: <http://localhost:8080/admin>

Sobald der erste Titel hochgeladen ist, geht der Sender los.

## Was geht

| | |
|---|---|
| **Musikpool** | MP3, M4A/AAC, FLAC, WAV, OGG, Opus, WMA, AIFF, WebM/MP4 hochladen oder einen YouTube-Link übernehmen. Gespielt wird zufällig aus der Hälfte, die am längsten nicht lief. |
| **Grenzen** | Höchstlänge für Musik (Standard 10 Minuten) und für Spots (2 Minuten), dazu eine maximale Dateigröße. Gemessen wird die echte Länge, nicht die Angabe im Dateikopf. |
| **Kürzen** | Im Musikpool lässt sich jeder Titel mit *Kürzen* auf einen Ausschnitt begrenzen: an der Lautstärkekurve Anfang und Ende ziehen, probehören, speichern. Mitten im Lied geschnittene Enden werden weich ausgeblendet. Die Datei bleibt ganz, das Kürzen ist jederzeit umkehrbar. DJs kürzen nur ihre eigenen Titel. |
| **Ansagen und Werbung** | Automatisch (Ansage alle *n* Titel, Werbeblock alle *n* Minuten) oder per Knopfdruck: über die Musik gelegt, sofort oder nach dem laufenden Titel. Aus der Rotation wird gezogen wie aus einem Lostopf: zufällig, aber jeder Spot kommt einmal dran, bevor sich einer wiederholt. Ohne Haken bei „in Rotation“ läuft ein Spot nur auf Knopfdruck oder nach Plan. |
| **Sendeplan** | Spots zu festen Uhrzeiten (an Wochentagen oder einmalig) oder immer direkt vor oder nach einem bestimmten Lied. Es gilt die Uhr des Servers, die Zeitzone steht in der `.env` unter `TZ`. Termine, während der Sender aus war, werden nicht nachgeholt. |
| **Sets** | Eigener Mix, der statt des Zufallsprogramms läuft: an Wochentagen, einmalig oder auf Knopfdruck, gemischt oder in fester Reihenfolge, für eine Dauer wie 2 Stunden, bis zu einer Uhrzeit oder einmal durch. Auf Wunsch mit eigener Ansage am Anfang und so lange ohne Werbung und andere Ansagen. Lieder ohne Haken bei „in Rotation“ laufen nur in ihren Sets. Nach einem Neustart geht das Set an derselben Stelle weiter. |
| **Doppelte Lieder** | Ein Knopf im Musikpool vergleicht alle Lieder am Klang und am Namen und schlägt vor, was weg kann. Gelöscht wird nur nach Bestätigung, in Sets und Sendeplan rückt der behaltene Titel nach. Dazu kommen Vorschläge für unsaubere Namen wie „(Official Video)“. Neue Uploads werden sofort verglichen. |
| **Speicherplatz** | Unter *Musik* steht, wie viel Platz Lieder und Spots belegen, wie viel auf dem Server frei ist und für wie viele Lieder das etwa reicht. Jeder Titel zeigt seine Größe, die Liste lässt sich danach sortieren. |
| **Klang** | Alle Titel werden auf gleiche Lautheit gebracht (−16 LUFS), Stille am Anfang und Ende entfällt, Musik wird überblendet. |
| **Liedwünsche** | Auf der Hörerseite Interpret und Titel angeben, auf Wunsch mit YouTube-Link. Der Admin entscheidet unter *Sendung*: „Als Nächstes“ spielt das Lied direkt nach dem laufenden, „Einreihen“ stellt es hinten an, oder er lehnt ab. Fehlt das Lied im Pool, wird es von YouTube geholt, ohne Link wählt der Admin aus den Suchtreffern. |
| **Einladen per Link** | Unter *Zugänge* einen Link für eine Person erstellen. Er funktioniert einmal, schaltet genau ein Gerät ohne Passwort frei und verfällt ungenutzt nach 7 Tagen. Jedes weitere Gerät braucht einen neuen Link, verlorene Geräte lassen sich einzeln sperren. |
| **Designs** | Magisches Auge, Kofferradio, Kassette, Plattencover, Anzeigetafel. Jeder wählt sein eigenes mit *Design* oben auf der Radioseite, es gilt für das Konto auf allen Geräten. Was die Anmeldung zeigt und alle, die nichts gewählt haben, legt der Admin unter *Einstellungen* als Standard fest. Offene Seiten wechseln sofort. Das passende Bild erscheint auch auf Sperrbildschirm und Autodisplay. |
| **Rollen** | *Hören*: nur Radio und Liedwünsche, kein Zugang zur Verwaltung. *DJ*: zusätzlich Musik hochladen und einreihen, ohne zu sehen, wer zuhört, was andere hochgeladen oder gewünscht haben und wie voll der Server ist. *Admin*: alles. |
| **Android-App** | Radio für Handy und Android Auto, mit Titel, Interpret, Bild und Laufzeit auf dem Autodisplay. Anmelden per Einmal-Link oder Passwort. Jedes Telefon steht unter *Zugänge* und lässt sich einzeln sperren. Siehe [android/README.md](android/README.md). |
| **Andere Geräte** | Stream-Adressen für VLC, Sonos oder Internetradios sind ausgeschaltet, weil man sie weitergeben kann. Unter *Einstellungen* lassen sie sich für DJs und Admins erlauben (auf der Hörerseite unten). Jede spielt dann nur auf einem Gerät gleichzeitig, und ein neues Passwort macht sie ungültig. |

## HTTPS und Zertifikate

Ohne HTTPS gehen Passwörter im Klartext durchs Netz. Sobald das Radio nicht nur im Heimnetz läuft, in
der `.env` einschalten:

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.https.yml
DOMAIN=radio.example.de
```

Danach `docker compose up -d --build`. Caddy holt das Server-Zertifikat automatisch. Dafür muss die Domain
auf den Server zeigen, und Port 80 und 443 müssen erreichbar sein. Für reine Heimnetz-Namen wie
`radio.home.arpa` stellt Caddy selbst eines aus, das der Browser einmalig bestätigen muss.

**Anmelden per Zertifikat:** Unter *Zugänge → Zertifikat erstellen* entsteht eine `.p12`-Datei für ein Gerät.
Nach dem Import kommt man ohne Passwort auf die Hörerseite. Für die Verwaltung ist immer zusätzlich das
Passwort nötig. Verlorene Geräte lassen sich dort einzeln sperren.

`CLIENT_CERT_MODE` legt fest, wie streng das ist:

- `verify_if_given` (Standard): Passwort **oder** Zertifikat
- `require_and_verify`: ohne Zertifikat kommt niemand auf die Seite. Vorher Zertifikate verteilen, auch das
  eigene. VLC, Sonos und Internetradios bleiben dann außen vor.

## Hinter nginx mit certbot

Statt des mitgelieferten Caddy geht auch ein eigenes nginx auf demselben Server. Anmelden per Zertifikat
gibt es dann nicht, `CERT_AUTH` darf hier auch nicht von Hand gesetzt werden. In der `.env` (ohne
`COMPOSE_FILE` und `DOMAIN`):

```bash
HTTP_PORT=127.0.0.1:8090    # nur nginx erreicht den Container
FORWARDED_ALLOW_IPS=*       # nur zusammen mit 127.0.0.1 sicher
```

`/etc/nginx/sites-available/radio`:

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name radio.example.de;

    # Obergrenze für Uploads; die eigentliche Grenze steht in der Verwaltung
    client_max_body_size 2000m;

    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;    # überschreiben, nicht anhängen
    proxy_set_header X-Forwarded-Proto $scheme;

    location / {
        proxy_pass http://127.0.0.1:8090;
        proxy_request_buffering off;
    }

    location = /stream.mp3 {
        proxy_pass http://127.0.0.1:8090;
        proxy_buffering off;
        proxy_read_timeout 1h;
        access_log off;    # die Adresse enthält persönliche Schlüssel
    }
}
```

```bash
apt install nginx certbot python3-certbot-nginx
ln -s /etc/nginx/sites-available/radio /etc/nginx/sites-enabled/radio
nginx -t && systemctl reload nginx
certbot --nginx -d radio.example.de --redirect
```

## Betrieb

**Passwort vergessen**

```bash
docker compose exec radio python -m app.reset_password admin
```

**Backup** (Musik, Konten und Einstellungen liegen im Volume `radio-data`)

```bash
docker compose stop radio
docker compose run --rm --no-deps -T radio tar czf - -C /data . > radio-backup.tgz
docker compose start radio
```

**YouTube**: yt-dlp aktualisiert sich täglich selbst, weil YouTube ständig etwas ändert. Verlangt YouTube
trotzdem eine Anmeldung („confirm you’re not a bot“, häufig auf gemieteten Servern), hilft eine exportierte
Cookie-Datei:

```bash
docker compose exec -T radio sh -c 'cat > /data/cookies.txt' < cookies.txt
```

**Neustart**: Der Sender macht mit einem neuen Titel weiter, Hörer werden automatisch wieder verbunden. Bleibt
das Signal 30 Sekunden aus, beendet sich der Prozess, und Docker startet ihn neu.

## Rechtliches

Ein Passwort macht einen Sender nicht automatisch privat im Sinne des Urheberrechts. Wer in Deutschland
geschützte Musik an mehr als den engsten persönlichen Kreis streamt, braucht Lizenzen von GEMA und GVL. Das
Herunterladen von YouTube verstößt gegen deren Nutzungsbedingungen, sofern der Rechteinhaber es nicht erlaubt.

## Entwicklung

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # ffmpeg muss installiert sein
.venv/bin/pytest -n auto
```

| Datei | Aufgabe |
|---|---|
| `app/engine.py` | Mischer, MP3-Kodierer und Verteilung an die Hörer |
| `app/rotation.py` | entscheidet, was als Nächstes läuft |
| `app/schedule.py` | Sendeplan: Uhrzeiten und „vor/nach einem Lied“ |
| `app/sets.py` | Sets: Start, Reihenfolge, Ende |
| `app/check.py`, `app/fingerprint.py` | doppelte Lieder finden und aufräumen, Vergleich am Klang |
| `app/names.py` | Titel und Interpret lesen und vergleichen |
| `app/wishes.py` | Liedwünsche |
| `app/lineup.py` | Warteschlange und „Als Nächstes“ |
| `app/static/designs/` | Designs, je ein Ordner mit `style.css`, `cover.png` und `preview.png`. Ein neues kommt zusätzlich in `Design` (`app/settings.py`) und `DESIGNS` (`common.js`). |
| `app/ingest.py` | Uploads und YouTube prüfen und einmessen |
| `app/covers.py` | Bilder zu den Liedern für die App |
| `app/main.py` | Seiten und API |
| `app/auth.py`, `app/certs.py` | Konten, Sitzungen, Einmal-Links, Zertifikate |
| `android/` | Android-App, siehe [android/README.md](android/README.md) |
