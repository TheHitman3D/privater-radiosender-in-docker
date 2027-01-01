# Android-App

Spielt das Radio auf dem Handy, auf dem Sperrbildschirm und in Android Auto: mit Titel, Interpret, Bild und
Laufzeit. Ab Android 8.

## Installieren

1. `privatradio.apk` auf das Telefon laden und öffnen. Android fragt einmal, ob es Apps aus dieser Quelle
   installieren darf.
2. In der App anmelden, am einfachsten mit einem Einladungslink (*Zugänge → Per Link einladen* oder *Neuer
   Geräte-Link*). Den Link am Telefon öffnen und „In der Android-App öffnen“ antippen oder ihn in der App
   einfügen. Mit Adresse, Name und Passwort geht es auch.

Jedes Telefon steht danach unter *Zugänge* als „App auf …“ und lässt sich dort sperren. Die App darf nur hören,
auch wenn sich ein Admin anmeldet. Das Passwort wird nicht gespeichert.

Unterwegs muss das Radio über **HTTPS** erreichbar sein. Ohne HTTPS verbindet sich die App nur mit Adressen im
Heimnetz. Anmelden per Zertifikat kann die App nicht.

## In Android Auto einschalten

Android Auto blendet Apps aus, die nicht aus dem Play Store kommen. Einmalig am Telefon:

1. *Einstellungen* des Telefons öffnen, nach „Android Auto“ suchen und öffnen.
2. Ganz unten mehrmals auf *Version* tippen, bis die Frage nach den Entwicklereinstellungen kommt, und bestätigen.
3. Oben rechts im Menü *Entwicklereinstellungen* öffnen und *Unbekannte Quellen* einschalten.
4. Unter *App-Übersicht anpassen* prüfen, ob das Radio angehakt ist, und das Telefon neu mit dem Auto verbinden.

## Selbst bauen

Braucht ein JDK ab Version 17 und das Android-SDK (`ANDROID_HOME`), am einfachsten über Android Studio.

```bash
./gradlew testDebugUnitTest assembleRelease     # app/build/outputs/apk/release/
```

Android nimmt ein Update nur an, wenn es mit demselben Schlüssel signiert ist wie die installierte App. Dazu
`privatradio.jks` und `signing.properties` in diesen Ordner legen. Beide gehören nicht ins Repository, git
ignoriert sie. Ohne sie entsteht eine unsignierte Datei, die sich nicht installieren lässt.

Der Test `AndroidAutoTest` bedient die App über dieselbe Schnittstelle wie Android Auto. Er braucht ein
angeschlossenes Telefon oder einen Emulator und ein laufendes Radio:

```bash
./gradlew connectedDebugAndroidTest \
  -Pandroid.testInstrumentationRunnerArguments.radio=10.0.2.2:8080 \
  -Pandroid.testInstrumentationRunnerArguments.name=… \
  -Pandroid.testInstrumentationRunnerArguments.password=…
```

| Datei | Aufgabe |
|---|---|
| `Station.kt` | Adresse, Anmeldung und Abfragen beim Radio |
| `RadioPlayer.kt` | Wiedergabe, neu verbinden, laufender Titel mit Bild und Position |
| `RadioService.kt` | Verbindung zu Android Auto, Sperrbildschirm und Lenkradtasten |
| `MainActivity.kt` | Anmeldung und Bedienung am Telefon |
