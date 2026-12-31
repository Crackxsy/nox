# Produktideen: Übersicht für spätere Planung

> Working notes for maintainers, in German. They list product ideas only; nothing here is a
> promise or a schedule.

Diese Seite sammelt die Produktfunktionen, die für Nox angedacht sind, als Titel mit einem Satz,
gruppiert nach Welle und Bündel des Fahrplans. Sie ist eine Landkarte, kein Auftrag: Gebaut wird in
der Reihenfolge der Warteschlange in [HANDOVER.md](HANDOVER.md), und jede Idee bekommt vor dem Bau
einen eigenen Entwurf mit Tests.

- **Bewertung:** Ob eine Idee „ja“, „später“ oder „nein“ ist, entscheidet der Besitzer in seinem
  „Ideenbord“-Artefakt. Diese Bewertung liegt bewusst nicht im Repo. Ideen, die dort mit „nein“
  bewertet sind, fehlen hier.
- **Nummern:** Die Zahl vor dem Titel ist die laufende Nummer der Idee. Sie dient nur zum
  Wiederfinden in dieser Liste und gehört nicht in Code, Kommentare oder den Changelog (dort steht
  die Regel in Worten, siehe `scripts/check_planning_ids.py`).
- **Grenzen:** Jede Idee mit Folgen (Geld, Nachrichten nach außen, private Daten, Eingriffe in die
  reale Welt) läuft durch die Rechte-Schicht („die Leine“) und bleibt ab Werk auf „fragen“ oder
  „nie“. Spiele bleiben reine Beobachtung, solange die Code-Grenze in CI besteht.
- **Welle 11 nach Welle 12:** Die Mondfahrten (Welle 11) kommen in der Reihenfolge zuletzt und
  sind befristete Versuche mit Abbruchkriterium.

## Bereits umgesetzt

- **16 Sprachdetektor und ehrliches Mikrofon**: Der neue Sprachdetektor, der Echoschutz erster Stufe und die klare Meldung bei fehlendem Hörmodell werden fertig geprüft und gemergt.
- **19 Lass mich ausreden**: Nox lernt, wie lange eine Person Pausen macht, und wartet entsprechend.
- **22 Zwischenzeichen beim Warten**: Dauert eine Antwort länger, gibt Nox nach kurzer Zeit eine Bewegung oder einen leisen Laut statt Stille, nie als Floskelschleife.
- **24 Stille Quittung**: Bei klaren Befehlen antwortet Nox nicht mit einem Satz, sondern mit kurzem Klang und Nicken.
- **31 Neue 3D-Figur mit Mund**: Die kleine körperhafte Figur mit sprachgesteuertem Mund aus dem offenen Entwurf wird Standard und auf Blickkontakt, Größen und Helligkeit geprüft.
- **38 Klanghandschrift**: Ein kleiner eigener Satz weicher Töne für gehört, fertig, Rückfrage und Fehler, leise und abschaltbar.
- **46 Erste Antwort mit Stimme**: Nach der Einrichtung installiert Nox die Standardstimme mit Zustimmung, spricht wirklich, öffnet die Oberfläche und sagt klar, was noch fehlt.
- **159 Lesbare Rückfragen**: Jede Bestätigung zeigt den echten Befehl und seine Wirkung in einfachen Worten statt Kurzzeichen.
- **161 Privatmodus**: Auf Zuruf wird Gesprochenes nicht gespeichert, sichtbar an Figur und Oberfläche.

## Welle 0: Blocker und Auslieferung

**0A Sicherheits-Blocker**

- **160 PIN auf jedem Weg**: Die Sicherheits-PIN lässt sich auf jeder Plattform geführt anlegen, ändern und zurücksetzen.
- **166 Nie leer starten**: Datenbanken werden rotierend gesichert, kaputte Einstellungen lockern nichts, die Wiederherstellung ist geführt. *Stand: Sicherung und kein stiller Leerstart sind gemergt (#250).*
- **169 Ehrliche Statuspunkte**: Grün gibt es nur bei frisch geprüften Daten, sonst steht dort "unbekannt" mit Grund.

**0B Auslieferung 0.6.0**

- **52 Ein Download, ein Doppelklick**: Ein signiertes oder ehrlich als unsigniert erklärtes Installationspaket mit Prüfsumme bringt alles mit, ohne Programmierwerkzeuge.
- **53 Installationsprobe auf leerem Rechner**: Eine automatische Probe installiert auf einer frischen virtuellen Maschine, spricht einen Testsatz und deinstalliert wieder.
- **172 Erstes echtes Release**: Eine signierte Vorabversion mit Dateien durchläuft einmal die ganze Kette, danach fester Takt.
- **177 Reifestufen sichtbar**: Jede Funktion trägt in der Oberfläche fertig, im Aufbau oder Experiment; Experimente sind ab Werk verborgen.
- **178 Freie Zweitstimme**: Die lizenzlich problematische Ersatzstimme wird durch eine freie ersetzt.

## Welle 1: Figur-Feinschliff

**1A Figur zeigt Zustand**

- **12 Untertitel an der Figur**: Was Nox sagt und was er verstanden hat, erscheint kurz als Sprechzeile bei der Figur, abschaltbar und in groß. *Stand: Nox' eigene Sätze sind gemergt (#290), das Verstandene noch nicht.*
- **25 Stil pro Satz**: Eine Stil-Angabe je Satz, die die Stimme auch hörbar umsetzt: ruhig bei Warnungen, leise nachts, lebhafter beim Spiel.
- **33 Körpersprache für Ehrlichkeit**: Unsicher heißt Kopf schief, nicht gehört heißt Hand am Gesicht, privat heißt sie dreht sich weg und hält die Augen zu. *Stand: Unsicherheit und wartende Rückfrage sind gemergt (#292).*
- **35 Schlafen und Aufwachen**: Nachts oder bei ausgeschaltetem Mikrofon liegt sie sichtbar schlafend, beim Wecken reckt sie sich kurz, ohne die Antwort zu verzögern. *Stand: gemergt (#291).*

## Welle 2: Fundament Vertrauen und Modellwahl

**2A Rechte an einer Stelle**

- **176 Zugriffsrechte an einer Stelle**: Nur-Lese-Anfragen und Rollenrechte werden bei der Registrierung erklärt statt aus Namensendungen erraten.
- **259 Eigeninitiative-Stufen**: Je Fähigkeit stellt man ein, wie viel Nox allein tun darf: aus, nur auf Anfrage, mit Vorschlag, oder selbstständig mit Meldung, dazu fertige Profile wie „Ruhig“ oder „Kümmerer“.
- **266 Plausibilitätsprüfer vor Folgen**: Vor Handlungen mit Folgen prüft ein zweiter, kleiner Blick, ob Befehl und Handlung zusammenpassen (zum Beispiel „lösche alles“ bei einem Ordner), und fragt bei Zweifel nach.
- **270 Zugriffs-Wächter für Mikrofon und Kamera**: Nox zeigt, welches Programm gerade Mikrofon oder Kamera nutzt, und meldet unerwartete Zugriffe in einem Satz.
- **319 Die Leine**: Alles, was Nox aus eigenem Antrieb tut, läuft durch eine Rechte-Schicht mit vier Bereichen: Geld, Nachrichten nach außen, private Daten, Eingriffe in die reale Welt.

**2B Quittung und Rückweg**

- **48 Warum geht das nicht**: Auf diese Frage prüft Nox Dienste, Zugänge und Geräte, nennt eine Ursache in einem Satz und bietet die Reparatur an.
- **151 Quellenlage nennen**: Antworten tragen, ob nachgesehen, aus dem Gedächtnis oder vermutet.
- **152 Warum hast du das getan**: Nox erklärt jede eigene Handlung aus dem Protokoll in einem Satz statt nachträglich etwas zu erfinden.
- **158 Der Rückwärtsgang**: Alles, was Nox ändert, hinterlässt eine Quittung in Menschensprache und wenn möglich einen Rückweg.

**2C Aufgaben-Dirigent**

- **E1 Modellerkennung und Wahl**: Je Aufgabe das passende Modell wählen, mehr lokal, Tokens sparen.
- **143 Lokales Modell wirklich messen**: Alle Werkzeuge werden mit lokalen Modellen im Prüfstand gemessen, mit Mindestquote vor jedem Release.
- **145 Werkzeuge vorsortieren**: Ein kleines Modell wählt vor dem großen nur die passenden Werkzeuge aus.
- **254 Aufgaben-Dirigent**: Nox wählt je Aufgabe das kleinste Modell, das sie gut genug löst (lokal klein, lokal groß, Cloud), prüft es mit einer Probe und nennt auf Wunsch den Grund.

**2D Sparbuch und Nachladen**

- **255 Token-Sparbuch**: Nox zeigt in Klartext, was Cloud-Nutzung diesen Monat gekostet hat, was lokal erledigt wurde und was das gespart hat, mit einstellbarer Obergrenze und Rückfrage vor teuren Aufgaben.
- **260 Modell nach Bedarf nachladen**: Braucht eine Aufgabe ein Modell, das fehlt (etwa Bilder verstehen), nennt Nox Größe und Lizenz, lädt es nach Ja und räumt es nach Wochen ohne Nutzung wieder auf.

**2E Schnell ohne Modell**

- **23 Sofort-Antworten**: Häufige Sätze zu Uhrzeit, Licht und Timer laufen komplett ohne Sprachmodell mit vorbereiteten Bestätigungen.
- **144 Regeln zuerst, Modell danach**: Ein fester Satzversteher deckt die häufigsten Anliegen ohne Modell ab und lernt aus bestätigten Umformulierungen neue Muster.

**2F Zweiter Kopf**

- **142 Zweitmeinung auf Wunsch**: Bei wichtigen Fragen holt Nox nach Zustimmung eine zweite Antwort und nennt, wo sich beide widersprechen.
- **156 Starker Rechner als Denkhelfer**: Ein leistungsfähiger Rechner im Heimnetz übernimmt das Denken für Mini-Server und Handy, solange er an ist.

**2G Sicher aktualisieren**

- **54 Aktualisieren und Entfernen per Satz**: "Aktualisiere dich" und "vergiss alles" führen sicher durch Sicherung, Update, Rückfall oder vollständiges Löschen.
- **173 Update mit Selbstprobe**: Nach einem Update prüft Nox Stimme, Mikrofon und Werkzeuge und rollt bei Fehlschlag zurück, auch unter Windows.

## Welle 3: Figur und Gespräch

**3A Figur hält und zeigt**

- **32 Hände, die Dinge halten**: Die Figur hält sichtbar, woran sie arbeitet: eine kleine Uhr beim Timer, ein Blatt beim Lesen, eine Lampe beim Licht.
- **34 Figur läuft zum Fenster**: Spricht Nox über ein Programmfenster, läuft die Figur an dessen Rand und deutet darauf.
- **93 Stille Gesellschaft**: Ein ruhiger Mitarbeitsmodus: Die Figur arbeitet sichtbar mit, sagt nichts und meldet nur Pausen.

**3B Ein Körper, ein Aussehen**

- **30 Ein Körper, ein Ort**: Die Figur ist immer an genau einem Gerät sichtbar und wandert dorthin, wo man mit ihr spricht.
- **37 Kleine Andenken**: Gelungene gemeinsame Dinge hinterlassen dezente Andenken im kleinen Zuhause der Figur, ohne Punkte, Hunger oder Druck.
- **39 Ein gemeinsames Aussehen**: Dashboard, Figur, Handy und Overlay teilen Farben, Licht, Schrift und Bewegung wie aus einem Film.

**3C Der fließende Satz**

- **13 Der fließende Satz**: Nox versteht schon beim Sprechen, zeigt eine Vorschau und nimmt Korrekturen im selben Atemzug an.

**3D Gespräch prüfen und nachfragen**

- **20 Nachfragen statt raten**: Bei unsicherer Erkennung nennt Nox nur die zwei wahrscheinlichsten Deutungen: "Küche oder Keller?" Ein Wort reicht als Antwort.
- **21 Wörter beibringen**: Sagt man "nein, das heißt so", merkt sich Nox Aussprache und Schreibweise für Namen, Räume und Spiele.
- **28 Gesprächs-Prüfstand**: Erfundene Sätze mit Lärm, Echo und Unterbrechungen laufen automatisch durch die ganze Sprachkette.

**3E Faden und Charakter**

- **26 Faden wieder aufnehmen**: Nach einer Unterbrechung sagt man "weiter", und Nox fährt an der Stelle fort.
- **149 Längerer Gesprächsfaden**: Statt nur weniger letzter Beiträge hält Nox eine laufende Zusammenfassung des Gesprächs.
- **150 Charakter mit Beispielen**: Persönlichkeit entsteht aus wenigen Beispielwechseln und einem kleinen ehrlichen Zustand, regelbar mit Sätzen wie "sei knapper".

**3F Fläche und Vergleich**

- **1 Die Fläche**: Nox bekommt eine ruhige 2D- und 3D-Fläche, leer oder mit Raster, auf die er legt, was gerade gemeint ist.
- **9 Vergleichstisch**: Auf "vergleich diese zwei" legt Nox beide nebeneinander und markiert die Unterschiede.

**3G Zeigen**

- **2 Zeigen mit Lichtkegel**: Während Nox erklärt, wandert ein ruhiger Lichtkegel über die Dinge, von denen er gerade spricht.
- **3 Das da mit Finger oder Maus**: Man tippt oder zeigt mit der Maus auf etwas und sagt: erklär das, mach das größer, weg damit.
- **180 Sprechende Anleitung**: Das Handbuch steckt in Nox: "Wie mache ich das?" wird durch Vorführen beantwortet, aus Texten, die bei jeder Version getestet werden.

**3H Erster Eindruck**

- **45 Erststart als Filmszene**: Nach dem Start ist nur die Figur da, stellt sich vor und prüft im Gespräch Mikrofon, Stimme, Denken und Datenschutz.
- **51 Mikrofon-Assistent**: Nox lässt einen Probesatz sprechen, zeigt den Pegel, wählt das beste Mikrofon und erklärt fehlende Systemrechte mit einem Knopf dorthin.
- **182 Gut-sehen-Satz**: Ein Satz schaltet große Darstellung, hohen Kontrast und langsames Sprechen gemeinsam ein.

## Welle 4: Gedächtnis, Personen und Privatsphäre

**4A Gedächtnis zum Anschauen**

- **146 Gedächtnis zum Anschauen**: Alles Gemerkte liegt als verständliche Karten nach Menschen, Orten und Vorlieben da, jede mit Herkunft und Löschknopf.
- **147 Vergiss das per Satz**: "Vergiss die letzte Stunde" oder "alles zu diesem Thema" löscht in allen Speichern und bestätigt, was entfernt wurde.
- **148 Wissen mit Verfallsdatum**: Erinnerungen tragen Zeitraum und Sicherheit, Veraltetes wird nachgefragt statt behauptet.
- **215 Widerspruchs-Finder**: Merkt Nox, dass zwei gespeicherte Angaben nicht zusammenpassen, etwa zwei Adressen oder zwei Termine, fragt er einmal nach, welche gilt.

**4B Verschlüsselt und geheim**

- **49 Geheimniskanal**: Passwörter und Schlüssel werden nie gesprochen oder ans Modell gegeben, sondern in ein eigenes lokales Feld getippt oder vom Handy gescannt.
- **167 Verschlüsselung auf der Platte**: Gedächtnis und Verlauf liegen verschlüsselt gespeichert, mit verständlichem Wiederherstellungsschlüssel.

**4C Privates genau**

- **162 Drei klare Privat-Wörter**: Nicht mitschreiben, nicht in die Cloud und nichts ansehen werden als deutlich verschiedene Sätze und Zeichen geführt.
- **163 Datenfluss-Fenster**: Eine einfache Ansicht zeigt live und rückblickend, was das Haus verlassen hat, an wen und wie viel.
- **168 Private Fenster genau treffen**: Private Bereiche legt man durch Zeigen auf ein Fenster an statt über grobe Wortmuster, und Nox sagt, wenn er deshalb nichts sieht.
- **170 Bericht zum Mitschicken**: Nox erstellt auf Wunsch eine bereinigte Diagnosedatei, die man vorher lesen kann.

**4D Selbstprüfung**

- **256 Selbstdiagnose**: Nox liest wöchentlich sein eigenes Fehlerprotokoll, fasst zusammen, woran er scheiterte, und bereitet für Wiederkehrendes einen Verbesserungsvorschlag oder Pull-Request vor, den man nur freigibt.
- **261 Selbst-Angriffsprobe**: Nox spielt wöchentlich erfundene Angriffssätze gegen sich selbst durch und meldet, ob jede Sicherheitsregel gehalten hat.

**4E Profile in Sätzen**

- **57 Weniger Schalter, mehr Sätze**: Profile, Privatsphärestufen und Modi werden zu wenigen Alltagszuständen zusammengelegt, die man aussprechen kann.
- **58 Einstellungen als Sätze**: Statt Formularseiten zeigt Nox lesbare Sätze wie "Nach 22 Uhr spreche ich leise".

**4F Partner und Gäste**

- **59 Hilfe von Angehörigen**: Eine vertraute Person darf nach ausdrücklicher Zustimmung für begrenzte Zeit mit einrichten, sichtbar und jederzeit abbrechbar, ohne private Inhalte zu sehen.
- **164 Gäste-Modus**: Besuch bekommt auf Zuruf eingeschränkte Rechte: Licht und Musik ja, Privates nein, mit automatischem Ende.
- **247 Partner-Modus**: Eine zweite Person bekommt einen eigenen Zugang mit begrenzten Rechten, etwa Einkaufsliste, gemeinsames Licht und gemeinsame Termine, aber nicht Gedächtnis, Chats oder Dateien.
- **253 Vertretung auf Zeit**: Eine benannte Person darf für einen festen Zeitraum bestimmte Haus-Aufgaben über Nox auslösen, etwa Rollläden oder Post, danach erlischt das Recht.

**4G Kinder, Stimmen, getrennte Köpfe**

- **14 Stimmenpass und Tonfall**: Nox erkennt auf Wunsch, wer spricht, und passt Lautstärke und Länge an leises oder eiliges Reden an.
- **165 Kindgerechte Stufe**: Ein Profil mit einfacher Sprache, ohne Käufe, Chat oder Systemzugriff, von Erwachsenen eingerichtet.
- **249 Getrennte Köpfe, ein Haushaltsfach**: Jede Person hat ein eigenes, strikt getrenntes Gedächtnis, dazu gibt es ein gemeinsames Fach für Haushaltswissen wie WLAN-Name oder Müllabfuhr.

## Welle 5: Ereignisse und Alltag

**5A Ereignisbus**

- **71 Anwesenheit ohne Kamera**: Gekoppelte Geräte im WLAN und Aktivität am Rechner ergeben grob zuhause oder weg, immer sichtbar und abschaltbar.
- **89 Wächter für alles**: "Beobachte diese Seite oder diesen Wert und sag Bescheid": Die vorhandenen Wächter werden vollständig per Sprache anlegbar, mit Liste und Pause.
- **90 Erinnern im richtigen Moment**: Erinnerungen hängen an Situationen: wenn ich am Rechner bin, wenn das Spiel vorbei ist, wenn ich nach Hause komme.

**5B Kern in Scheiben (nebenher)**

- **175 Kern kleiner schneiden**: Der große Kern wird in klare Dienste mit Verträgen zerlegt, und Datenbankzugriffe blockieren den Ablauf nicht mehr.

**5C Alltag-Kern**

- **78 Timer, Wecker, Küchenuhr**: Mehrere benannte Timer und Wecker, sichtbar an der Figur und auf der Fläche, auch offline und nach Neustart.
- **79 Wetter mit Folgen**: Nox sagt nicht nur das Wetter, sondern was es für den Tag heißt: Wäsche reinholen, Fenster zu, früher los.
- **80 Kalender schreiben**: Termine per Satz anlegen, verschieben und absagen, mit Rücklesen und Rückgängig.
- **85 Morgensatz**: Ein kurzes Briefing in drei Sätzen, nur wenn jemand da ist, und Nox lernt, was man überspringt.

**5D Musik und Listen**

- **81 Musik per Zuruf**: Eigene Sammlung und laufende Abspieler steuern, beim Reden leiser werden und Musik von Raum zu Raum weitergeben.
- **83 Gemeinsame Zettel**: Einkauf und Aufgaben als gemeinsame Listen, in jedem Raum zurufbar und am Handy abhakbar.
- **224 Musik, die mitlernt**: Nox wählt aus der lokalen Bibliothek Musik nach Tätigkeit und Tempo, merkt sich Überspringen und Wiederholen und sagt nach einer Woche, was er daraus gelernt hat.

**5E Küche und Vorrat**

- **88 Kochen ohne Anfassen**: Rezept Schritt für Schritt mit umgerechneten Mengen, passenden Timern und "weiter" oder "nochmal" per Stimme.
- **216 Vorrat im Kopf**: Man sagt, was eingekauft oder aufgebraucht ist, Nox führt den Vorrat, plant mit Vorlieben den Wochenessensplan und schreibt die fehlende Einkaufsliste.
- **238 Packliste und Reiseplan**: Aus „Wochenende am Meer, zwei Tage“ macht Nox eine Packliste nach Wetter und Dauer, Erinnerungen für Abfahrt und Unterlagen und ein „Ist alles aus?“ vor dem Losgehen.

**5F Kleine Helfer**

- **92 Aufräum-Etappen**: Nox teilt Aufräumen oder Papierkram in kleine Schritte mit Timer und bleibt als Gesellschaft dabei.
- **97 Routinen nachhaken**: Wiederkehrende Einnahmen oder Pflegeschritte werden nachgefragt, bis sie bestätigt sind, ohne medizinische Bewertung.
- **210 Später-Liste mit Passform**: Sagt man „Das will ich später lesen oder ansehen“, merkt sich Nox den Eintrag mit Länge und bietet an freien Abenden drei passende an.
- **237 Fokusblock mit Aufholbericht**: Im Fokusblock schaltet Nox Meldungen stumm, dimmt das Licht und startet den Timer, und danach nennt er in drei Sätzen, was inzwischen Wichtiges kam.
- **239 Verleihbuch**: Sagt man „Ich habe die Bohrmaschine verliehen“, notiert Nox es und erinnert nach einer vereinbarten Zeit freundlich.

**5G Wissen und Ruhebildschirm**

- **7 Ruhebildschirm für alte Tablets**: Ein dauerhaft sichtbarer Bildschirm zeigt nur, was heute wirklich zählt, höchstens drei Dinge.
- **209 Handbuch-Hort**: Man sagt oder zeigt Nox den Gerätenamen, er legt Handbuch und Wartungshinweise lokal ab und antwortet „Wie entkalke ich das?“ mit Abschnitt und Seite.

**5H Bedienen ohne Sprechen**

- **183 Bedienen ohne Sprechen**: Alles Gesprochene geht auch über große Kacheln, Symbole oder einen einzelnen Schalter mit Durchlauf.

## Welle 6: Hände am PC

**6A Bedienelemente und Generalprobe**

- **99 Bedienelemente statt Pixel**: Nox liest die Struktur der Fenster über die Bedienungshilfen des Systems und trifft benannte Knöpfe statt Koordinaten.
- **100 Generalprobe vor der Tat**: Vor mehrteiligen Aktionen zeigt Nox eine Vorschau: Diese Dateien wandern, diese Knöpfe werden gedrückt.

**6B Zeig mir, wo**

- **98 Zeig mir, wo ich klicken muss**: Statt selbst zu klicken markiert Nox auf dem Bildschirm die richtige Stelle, erklärt den Schritt und prüft das Ergebnis.
- **104 Fehlermeldung erklären**: Auf Zuruf liest Nox das aktuelle Fenster, erklärt den Fehler in einfachen Worten und nennt den nächsten Schritt.

**6C Käfig für Erweiterungen**

- **111 Käfig für Erweiterungen**: Plugins und selbst gebaute Fähigkeiten laufen in echter Sandbox mit erzwungenen Netz- und Dateigrenzen.
- **226 Einweg-Werkzeug aus einem Satz**: Für Aufgaben wie „Benenne alle Fotos nach Datum um“ schreibt Nox ein Wegwerf-Skript, erklärt in Klartext, was es tut, probiert es an Kopien und löscht es danach.

**6D Ordnung und Suche**

- **102 Ordner sortieren mit Rückweg**: Nox schlägt für den Download-Ordner eine Ordnung vor, zeigt sie, führt sie rücknehmbar aus und merkt sie sich.
- **103 Datei nach Erinnerung finden**: Suche nach Inhalt und Beschreibung wie "das Bild mit dem roten Auto", lokal indexiert.
- **185 Platzfresser finden**: Nox listet doppelte Dateien, alte Installationsprogramme und riesige vergessene Dateien mit dem Platzgewinn je Gruppe und schiebt auf Zuruf nur in den Papierkorb.

**6E Werkzeuge per Satz**

- **105 Warum ist der Rechner langsam**: Nox nennt den Verursacher in einem Satz und bietet an, ihn zu beenden oder später zu melden.
- **184 Programm auf Zuruf besorgen**: Nox sucht ein gewünschtes Programm in der Paketverwaltung des Systems, nennt Herausgeber, Größe und Lizenz in einem Satz und installiert es erst nach einem Ja, samt Eintrag zum späteren Entfernen.
- **186 Stapelarbeit per Satz**: Nox verkleinert Bilder, fügt PDFs zusammen, wandelt Videos oder Audio um und setzt Musiketiketten für einen ganzen Ordner, immer auf Kopien mit Vorschau des ersten Ergebnisses.
- **190 Audio-Weiche per Satz**: Nox legt Ton um: „Spiel auf die Kopfhörer, Musik auf die Lautsprecher, anderes Mikrofon“ und stellt Lautstärke je Programm getrennt ein.

**6F Schreiben und Ablage**

- **106 Diktieren mit Umformulieren**: Man spricht frei, Nox setzt sauberen Text in das aktive Feld und ändert auf Zuruf Ton und Länge.
- **107 Zwischenablage mit Gedächtnis**: Das vorhin Kopierte ist auf Zuruf wieder da, Passwörter und private Bereiche werden nie gemerkt.
- **108 Arbeitsplatz herstellen**: Ein Satz öffnet Programme, ordnet Fenster auf Bildschirmen, setzt Licht und Ton und stellt später alles zurück.
- **109 Übergabe zwischen Geräten**: "Schick das auf den Laptop": Seite, Datei oder Timer wandert zu einem anderen gekoppelten Gerät.

**6G Selbsterweiterung mit Rückfrage**

- **47 Was ich noch nicht kann**: Nox nennt fehlende Fähigkeiten selbst und holt sie im Gespräch nach.
- **112 Selbsterweiterung bis zum Ende**: Nox baut eine fehlende Fähigkeit, testet sie, erklärt in drei Sätzen, was sie darf, und aktiviert sie erst nach Ja.
- **113 Wunschzettel der Fähigkeiten**: Alles, was Nox nicht konnte, landet sichtbar auf einem Wunschzettel, aus dem man bauen lassen oder Ideen weitergeben kann.
- **227 Durchsicht vor dem Commit**: Vor einem Commit liest Nox den Diff, nennt riskante Stellen, vergessene Aufräumreste und schreibt einen ehrlichen Commit-Text.
- **257 Fähigkeiten-Beschneider**: Nox listet Fähigkeiten, die lange nicht gebraucht wurden, und schlägt vor, sie abzuschalten, um Platz und Angriffsfläche zu sparen.

**6H Hintergrund und Web**

- **154 Hintergrundaufträge mit Karte**: Längere Recherchen laufen weiter, während man anderes tut, mit sichtbarem Fortschritt und Ergebnis als Karte.
- **187 Formular vorbereiten**: Nox liest ein Formular auf dem Bildschirm oder als PDF, füllt es aus einer vorher freigegebenen Angabenliste, markiert alle Lücken und sendet nie selbst ab.
- **188 Web-Aufgabe im Hintergrund**: Nox erledigt eine Aufgabe im Netz (Preise vergleichen, Öffnungszeiten, Produktdaten, Fahrplan) in einem eigenen abgeschotteten Browserprofil und liefert Schrittprotokoll samt Beleg-Bildern.

**6I Lernende Abläufe**

- **153 Vorschläge mit Bremse**: Nox bemerkt Wiederholungen und schlägt selten eine Abkürzung vor.
- **201 Abläufe aus Beobachtung**: Merkt Nox, dass dieselbe Folge von Handlungen dreimal vorkam, bietet er an, daraus einen Ablauf zu machen, und zeigt ihn in Klartext zur Freigabe.
- **202 Ausnahmen lernen**: Übersteuert man einen automatischen Ablauf, fragt Nox einmal „Soll das bei Regen oder am Wochenende immer so sein?“ und ergänzt die Bedingung.
- **203 Korrektur wird Regel**: Sagt man „Nein, die andere Lampe“, merkt sich Nox die Korrektur als Vorliebe mit Datum und Herkunft und fragt nach, bevor sie sich festsetzt.
- **207 Meldungen, die sich erziehen**: Wischt man eine Art von Meldung fünfmal weg, fragt Nox „Soll ich das lassen?“ und stellt sie ab oder auf weniger Aufdringlichkeit.

**6J Abläufe pflegen**

- **101 Vormachen statt Programmieren**: "Schau mir zu": Man führt Schritte aus, und Nox macht daraus lesbare Zeilen mit einem Namen, die man ändern kann.
- **204 Ablauf mit Lebenslauf**: Jeder Ablauf zeigt, wie oft er lief, wie oft man ihn übersteuerte und wie viel Zeit er spart, und Nox schlägt vor, tote Abläufe zu löschen.
- **205 Anleitung wird geführter Ablauf**: Man gibt Nox ein Rezept, eine Checkliste oder eine Bauanleitung als Text oder Foto, und er führt Schritt für Schritt mit Timern und Rückfragen.
- **206 Zeitgefühl lernen**: Nox misst, wie lange man wirklich für Alltagsdinge braucht (Weg, Duschen, Kochen), und plant Erinnerungen mit den echten Zeiten.
- **208 Vorbereitet, bevor ich frage**: Vor einem wiederkehrenden Termin bereitet Nox vor: Dokumente öffnen, Licht setzen, Wasserkocher an, Unterlagen bereitlegen, und sagt vorher in einem Satz, was er tut.

## Welle 7: Sinne: sehen und hören

**7A Kamera liest vor**

- **87 Zeig es der Kamera**: Man hält einen Brief, ein Etikett oder eine Fehlermeldung vor die Handykamera.
- **236 Brief erklären**: Nox liest das Foto eines Briefes, sagt in drei Sätzen, was drinsteht, was bis wann zu tun ist, und entwirft eine Antwort.

**7B Wo liegt das**

- **86 Wo habe ich das hingelegt**: Man sagt beim Weglegen, wo etwas ist, oder fotografiert es und fragt später danach.

**7C Anschauen statt Wecken**

- **18 Anschauen statt Wecken**: Wer will, lässt eine lokale Kamera nur erkennen, ob jemand zum Gerät schaut, und spart so das Weckwort.

**7D Bildschirm-Gedächtnis**

- **189 Bildschirm-Gedächtnis auf Wunsch**: Auf ausdrücklichen Wunsch legt Nox in Abständen Text-Schnappschüsse erlaubter Programme verschlüsselt ab und beantwortet „Welches Rezept hatte ich gestern offen?“.

**7E Bilder finden**

- **214 Fotosuche in Worten**: Man fragt „Zeig mir die Bilder vom See im Sommer mit dem roten Boot“, und Nox findet sie auf dem eigenen Rechner nach Inhalt, nicht nach Dateinamen.

**7F Echte Echounterdrückung**

- **15 Echte Echounterdrückung**: Nox rechnet seine eigene Stimme und die Medienwiedergabe aus dem Mikrofonsignal heraus.

**7G Weckwort und Geräusche**

- **17 Eigenes Weckwort anlernen**: Man sagt den Namen mehrmals in verschiedenen Entfernungen, und Nox baut daraus ein kleines lokales Weckwortmodell.
- **70 Geräusche verstehen**: Ein lokales Modell erkennt Türklingel, fertige Waschmaschine, laufendes Wasser oder Rauchmelderton und sagt es dort, wo man gerade ist.

## Welle 8: Spiele und Stream

**8A Spiel-Ruhe**

- **110 Sperre passend zum Spiel**: Die Sperre der Computersteuerung richtet sich nach dem wirklich laufenden geschützten Spiel statt nach dauerhaft geladenen Diensten und wird erklärt.
- **115 Spiel erkennen und merken**: Läuft ein neues Spiel, fragt Nox einmal nach dem Namen und stellt dann Ruhe, Leistungsschonung und Profil automatisch ein.
- **122 Pausenwächter**: Nach langen Sitzungen eine einzige leise Bemerkung zwischen zwei Runden, nie mitten im Spiel.
- **244 Sprechfenster im Spiel**: Nox erkennt Lobby, Ladebildschirm und Tod im Spiel und spricht ausschließlich dann, im aktiven Spiel bleibt er stumm und stellt nur Dringendes zurück.

**8B Spielbegleiter**

- **116 Spielwissen mit Quelle**: Auf Fragen zum laufenden Spiel recherchiert Nox, antwortet kurz ins Headset und nennt die Quelle, ohne Verstecktes aus dem Spiel auszulesen.
- **120 Spielstand-Tagebuch**: Nox hält auf Zuruf fest, wo man war und was man vorhatte, und erzählt es beim nächsten Start.
- **123 Mitfiebern auf dem Zweitbildschirm**: Die Figur reagiert neben dem Spiel knapp auf Sieg, Niederlage und Ladepausen, ohne Taktik zu verraten.
- **246 Gegen die eigene Bestzeit**: In Spielen mit Zeitwerten stellt Nox die eigene Bestleistung als Geist oder Ansage gegen die aktuelle Runde.
- **282 Zeitlupe auf Zuruf**: Nach einem tollen Spielzug ruft man „Nox, Wiederholung!“, und fünf Sekunden später läuft auf dem Zweitbildschirm die Szene in Zeitlupe, mit Zoom auf den entscheidenden Moment und gesprochenem Kommentar.

**8C Training und Last**

- **117 Rundenrückblick**: Nach der Runde drei Beobachtungen und eine Übung, sichtbar als kleine Grafik.
- **119 Erkennung auf echten Runden prüfen**: Die vorhandene Erkennung der Spielanzeige wird auf echten Aufnahmen gemessen oder klar als experimentell gekennzeichnet.
- **121 Bildraten-Quittung**: Nox misst seine eigene Last beim Spielen, drosselt Sprachmodell, Erkennung und Figur und zeigt hinterher, was er gekostet hat.
- **174 Leistungsbudgets messen**: Startzeit, Speicher, Leerlauflast und Antwortzeit werden auf schwacher Vergleichshardware je Version gemessen und angezeigt.

**8D Trainingsplan**

- **118 Trainingsplan aus Aufzeichnungen**: Aus gespeicherten Wiederholungen entsteht ein Übungsplan, dessen Fortschritt über Wochen gezeigt wird.

**8E Stream-Schutz**

- **127 Schutzschild für Privates**: Nox erkennt private Angaben auf dem Bildschirm und in eigenen Texten und deckt sie dank kurzer Verzögerung ab, ehrlich ohne Garantieversprechen.
- **130 Generalprobe mit erfundenem Publikum**: Aufbauend auf der Testwerkstatt spielt Nox vor dem Livegang erfundenen Chat und Ereignisse ein, ohne etwas zu senden.

**8F Stille Regie**

- **125 Stille Regie**: Nox flüstert beim Streamen Fragen und Ereignisse ins Headset und zeigt dem Publikum nur, was freigegeben wird.
- **126 Co-Moderator mit Stimme**: Nox spricht im Stream auf Zuruf oder in Pausen mit, mit Zeitverzögerung, Filter und sofortigem Stumm-Satz.
- **133 Chatstimmung und Zusammenfassung**: Nox erkennt Aufregung im Chat, meldet sie leise und löst damit die vorhandene Clip-Marke aus.

**8G Stream einrichten**

- **128 Streamprogramm-Hausarzt**: Nox erklärt Bildverluste, Überlastung und stumme Quellen in einem Satz und bietet die Behebung an.
- **129 Stream in einem Satz einrichten**: Nox prüft Rechner und Leitung, richtet Szenen, Ton und Qualität ein und macht eine Probeaufnahme zum Ansehen.
- **131 Moderne Chat-Plattform-Anbindung**: Wechsel auf die aktuelle Ereignis-Schnittstelle für Follows, Kanalpunkte, Umfragen, Vorhersagen, Titel und Moderation.

**8H Chat-Spaß**

- **132 Chatbefehle selbst erfinden**: Per Satz neue Befehle, Zitate, Zeitansagen und Verlosungen anlegen, aufbauend auf dem offenen Befehlszweig.
- **134 Punkte-Laden**: Zuschauer tauschen Teilnahmepunkte gegen Klänge, Hüte für die Figur oder eine Frage an Nox, ohne Echtgeldwert.
- **136 Gegner über mehrere Streams**: Der Chat kämpft gemeinsam gegen eine erfundene Gestalt, deren Fortschritt die Figur erzählt.
- **140 Gedächtnis für Stammgäste**: Nur freiwillig merkt sich Nox Kleinigkeiten zu Zuschauern, mit Vergiss-mich-Befehl und Löschfrist.

**8I Clips und Rückblick**

- **137 Clips fertig zum Posten**: Aus der Marke entsteht ein geschnittener Hochformat-Clip mit Untertiteln und Titelvorschlag, Hochladen nur nach Ja.
- **138 Stream-Rückblick**: Nach dem Ende eine ehrliche Zeitleiste mit Höhepunkten, Technikproblemen und einer Sache zum Verbessern.

## Welle 9: Zuhause

**9A Hausmodell**

- **62 Eigenes Hausmodell als Zentrale**: Räume, Geräte und Namen gehören Nox selbst, fremde Zentralen sind nur eine mögliche Quelle unter mehreren.
- **63 Direkte Adapter für lokale Geräte**: Lampen-Bridges, WLAN-Schalter, LED-Streifen und der gängige Nachrichtenbus im Heimnetz werden direkt angesprochen, jeder Adapter mit denselben Sperren.

**9B Geräte finden**

- **61 Welche Lampe war das**: Nox dimmt nacheinander jede gefundene Lampe, und man sagt, welche es war.
- **65 Geräte selbst finden**: Auf Wunsch sucht Nox im Heimnetz, nennt jedes Gefundene in normalen Worten und verbindet erst nach Ja.
- **267 Fremdgerät-Alarm**: Nox meldet ein neues, unbekanntes Gerät im Heimnetz mit Herstellerhinweis und lässt es mit einem Satz bestätigen oder blockieren.

**9C Regeln in Sätzen**

- **66 Wenn-dann in Sätzen**: Man sagt "Wenn ich abends den Rechner ausmache, geht das Licht im Flur an".
- **194 Hausregeln in Sätzen**: Man diktiert Regeln wie „Nach 22 Uhr nicht lauter als Stufe 3“ oder „Flurlicht nachts nur gedimmt“, Nox hält sie ein und erklärt freundlich, wenn etwas dagegen verstößt.

**9D Wie vorhin**

- **67 Mach es wie gestern Abend**: Nox merkt sich Raumzustände kurz lokal, stellt auf Wunsch einen früheren wieder her oder speichert ihn als Stimmung.
- **197 Licht folgt dem Tageslicht**: Nox passt Lichtfarbe und Helligkeit stufenlos an die Tageszeit an, mit einem Regler für „wie viel“ und einer Ausnahme per Satz.
- **198 Wie vorhin**: Nox merkt sich still den Zustand von Licht, Musik und Szenen und stellt auf Zuruf „wie vor einer Stunde“ wieder her.

**9E Raumplan und Zeitschieber**

- **5 Lebender Raumplan**: Die Wohnung liegt als kleines 3D-Modell auf der Fläche, Lampen leuchten darin so wie in echt.
- **6 Zeitschieber**: Ein Regler zeigt, wie Haus, Termine und Rechnerlast vor einer Stunde aussahen oder heute Abend aussehen werden.

**9F Strom und Melder**

- **72 Strom in Alltagssprache**: Mit Messsteckdosen erklärt Nox, was gerade Strom braucht und was über Nacht unnötig lief, mit Vorschlag zum Abschalten.
- **73 Hauswart**: Nox meldet gesammelt leere Batterien, nicht erreichbare Geräte und lange offene Fenster, höchstens einmal am Tag.
- **192 Lüften zur richtigen Zeit**: Mit einem Luftsensor sagt Nox „Im Schlafzimmer ist die Luft verbraucht, fünf Minuten lüften“ und meldet sich wieder, wenn das Fenster zu sein sollte.
- **193 Fertig-Melder per Stromprofil**: Nox erkennt am Stromverbrauch einer Steckdose, dass Waschmaschine, Trockner oder Spülmaschine fertig sind, und sagt es im Raum, in dem man gerade ist.

**9G Haus erklärt sich**

- **74 Ohne Nox geht es weiter**: Fällt der Kern aus, bleiben Grundfunktionen an den Geräten erhalten, und nach dem Neustart sagt Nox, was in der Zwischenzeit war.
- **199 Haus erklärt sich selbst**: Auf „Warum ist es im Flur kalt?“ verbindet Nox Sensoren, offene Fenster, Heizung und Wetter und nennt die wahrscheinlichste Ursache in zwei Sätzen mit dem Vorschlag, was zu tun ist.

**9H Räume und Ohren**

- **29 Antwort nur ans Ohr**: Auf Wunsch kommt die Antwort nur über Handy oder Kopfhörer statt über den Raumlautsprecher.
- **69 Altes Handy als Raum-Ohr**: Ein ausgedientes Handy wird per QR-Code zu Mikrofon, Lautsprecher und kleiner Figur in einem anderen Raum, mit sichtbarer Anzeige.
- **84 Sprachpost im Haus**: "Sag Bescheid, dass das Essen fertig ist": Die Nachricht wird dort abgespielt, wo die Person als Nächstes auftaucht.

**9I Nox-Box**

- **55 Ein Einrichtungsprogramm**: Die Logik des Linux-Skripts wandert in ein geprüftes Einrichtungsprogramm, das auch der Windows-Weg nutzt.
- **75 Nox-Box fertig einrichten**: Das fertige Image für den Mini-Server bekommt den noch fehlenden geführten Weg nach der ersten Übernahme und einen Download.
- **76 Sicherung auf Stick**: Der Mini-Server sichert sich verschlüsselt auf USB oder Netzspeicher und lässt sich daraus vollständig wiederherstellen.

**9J Unterwegs und Umzug**

- **56 Umzug per QR-Code**: Das alte Gerät zeigt einen Code, das neue scannt ihn, und Gedächtnis, Räume und Einstellungen ziehen verschlüsselt um.
- **77 Zugriff von unterwegs**: Ein geführter Weg über ein privates Netz erlaubt Nox am Handy außerhalb, ohne Portfreigaben.

**9K Schutz im Haus**

- **96 Notfallsatz**: Ein selbst gewählter Satz schaltet alle Lichter an, zeigt hinterlegte Notfallangaben und benachrichtigt eine Vertrauensperson, ohne einen Notruf vorzutäuschen.
- **265 Zeitschlüssel für Dritte**: Nox erstellt eine Zugangskarte als QR, mit der etwa Handwerker nur Tür oder Licht für zwei Stunden bedienen können, danach erlischt sie.
- **268 Lebenszeichen auf Wunsch**: Wer will, lässt Nox nach langer Stille im Haus fragen „Alles gut?“ und nur bei ausbleibender Antwort eine benannte Person verständigen.
- **307 Nox an der Haustür**: Klingelt es, während man duscht oder mitten in einer Runde steckt, meldet sich Nox über die Türsprechanlage: „Einen Moment bitte“ oder „Bitte vor die Tür legen, danke!“.
- **313 Evakuierungs-Regie**: Hört Nox einen Rauchmelder, schaltet es alle Lampen auf volle Helligkeit, fährt die Rollläden hoch, schaltet Herd- und Heizsteckdosen ab und sagt in jedem Raum den kürzesten Weg nach draußen an.

## Welle 10: Werkstatt

**10A Post und Chats**

- **82 Post vorlesen und sortieren**: Nox fasst neue E-Mails kurz zusammen, erkennt Fristen und legt Antwortentwürfe an.
- **91 Mitschrift mit Aufgaben**: Nach ausdrücklichem Start schreibt Nox ein Gespräch lokal mit, fasst zusammen und schlägt Aufgaben vor, mit sichtbarer Aufnahmeanzeige und Hinweis auf Einverständnis.
- **211 Versprochen-Zettel**: Mit Erlaubnis liest Nox ausgewählte Chats und Mitschriften und sammelt Zusagen wie „Ich schicke dir das morgen“ in einer Liste offener Versprechen.
- **212 Verpasstes aus Chats**: Nox fasst die freigegebenen Gruppen zusammen, was seit gestern entschieden wurde, und entwirft Antworten, schreibt aber nie selbst.
- **233 Freie Fenster belegen**: Auf „Ich will dreimal Sport pro Woche“ sucht Nox freie Kalenderfenster, schlägt drei Einträge vor und verschiebt sie sanft, wenn etwas dazwischenkommt.

**10B Belege und Fristen**

- **191 Tabelle aus Belegen**: Nox liest freigegebene PDFs und Fotos von Belegen und baut daraus eine Tabelle mit Datum, Händler und Betrag, die man als Datei bekommt.
- **213 Belege und Garantien**: Nox liest Foto oder PDF eines Kaufbelegs, merkt sich Datum, Händler, Betrag und Garantiefrist und beantwortet „Wann läuft die Garantie der Kaffeemaschine ab?“.
- **234 Fristenwächter**: Nox merkt Kündigungsfristen, Abo-Verlängerungen, Prüftermine und Ablaufdaten aus Belegen und erinnert rechtzeitig mit einem Entwurf zum Handeln.
- **235 Abo-Spürhund**: Aus einem exportierten Kontoauszug findet Nox wiederkehrende Abbuchungen, nennt Summe pro Jahr und markiert, was er für vergessen hält.
- **316 Kündigungs-Lotse**: Nox kämpft sich in einem eigenen Browserprofil durch ein verwinkeltes Kündigungsformular, erkennt versteckte Halteangebote und vorausgewählte Kästchen und stoppt vor dem letzten Klick mit einer Zusammenfassung: „Kündigung zum Monatsende, kein Zusatzangebot angenommen, abschicken?“.

**10C Schutz vor Betrug**

- **262 Betrugs-Radar**: Nox prüft eingefügte oder vorgelesene Nachrichten und Links auf bekannte Betrugsmuster, zeigt das echte Linkziel und erklärt in einem Satz, warum etwas verdächtig ist.
- **263 Codewort bei Geldbitten**: Verlangt eine Nachricht oder Sprachnachricht Geld oder Zugangsdaten, fordert Nox die vorher vereinbarte Rückfrage mit der Person außerhalb des Kanals an.
- **264 Konto-Gesundheit**: Nox prüft den Export einer Passwortverwaltung lokal auf doppelte und schwache Einträge und, mit Zustimmung, über einen anonymisierten Abgleich auf bekannte Datenlecks.
- **269 Fotos säubern vor dem Teilen**: Vor dem Teilen entfernt Nox Ortsdaten aus Fotos und verpixelt auf Wunsch Gesichter oder Kennzeichen.

**10D Spielen am Tisch**

- **94 Brettspielleiter**: Nox würfelt, zählt Punkte, kennt selbst beschriebene Regeln und führt als Erzähler durch den Abend.
- **240 Gleich starker Gegner**: Nox spielt Schach, Quiz oder Wortspiele und regelt seine Stärke fortlaufend so, dass die Gewinnchance bei etwa fünfzig Prozent bleibt.
- **241 Quiz aus eurem Wissen**: Nox baut Abendquiz aus freigegebenen Notizen und Themen des Haushalts und zählt Punkte je Person.
- **251 Abstimmen per Zuruf**: Auf „Was essen wir?“ fragt Nox reihum nach Vorschlägen, zählt Stimmen und verkündet das Ergebnis.

**10E Erzählen**

- **95 Geschichten mit Licht**: Beim Vorlesen ändern Lampen und leise Klänge die Stimmung zur Szene, und Zuhörer bestimmen den Verlauf mit.
- **243 Spielleiter mit Kampagnengedächtnis**: Nox leitet Rollenspielabende, würfelt, spielt Figuren mit eigener Stimme und erinnert sich über Wochen an Orte, Geheimnisse und Versprechen der Runde.

**10F Rätsel und neue Spiele**

- **242 Rätselraum und Schnitzeljagd**: Nox erfindet für den Haushalt eine Rätselkette mit Hinweisen auf Handys, Licht, Geräuschen und Sprachsteuerung und führt durch das Spiel.
- **245 Regeln erklären, Nox spielt mit**: Man erklärt Nox ein neues Spiel mit eigenen Worten, er wiederholt die Regeln in Listenform, fragt bei Unklarem nach und spielt dann mit.

**10G Lernen**

- **155 Lernstunde mit Nox**: Nox erklärt ein Thema, fragt ab, merkt sich Lücken und wiederholt sie in sinnvollen Abständen.
- **271 Wörter im Alltag**: Nox streut Fremdsprachen-Vokabeln in den Alltag (beim Kochen die Küchenwörter), gibt Aussprache-Rückmeldung und wiederholt nach der Vergessenskurve.
- **272 Lernkarten aus eigenen Unterlagen**: Aus Skripten und Notizen baut Nox Karteikarten, fragt ab und zeigt, welche Themen noch Lücken haben.
- **275 Nachhilfe ohne Verraten**: Nox gibt bei Aufgaben nur gestufte Hinweise, prüft den eigenen Ansatz und verrät die Lösung erst, wenn man sie verlangt.
- **277 Erklär-es-mir-Probe**: Man erklärt Nox ein Thema, als wäre er neu, und er zeigt am Ende, wo die Erklärung Lücken oder Sprünge hatte.

**10H Üben mit Rückmeldung**

- **228 Zuhörender Rubber-Duck**: Man erklärt Nox ein Problem, und er stellt nur Rückfragen an den Lücken, ohne zu lösen, bis man die Lösung selbst findet.
- **273 Redetrainer**: Nox hört einen Probevortrag und meldet Tempo, Füllwörter, Pausen und Längen in Zahlen.
- **276 Übungen aus dem eigenen Code**: Aus dem eigenen Projekt baut Nox kleine Übungen, etwa „Dieser Test schlägt fehl, finde den Fehler“, und prüft Lösungen.
- **278 Tandem-Lernen**: Zwei Personen lernen dasselbe Fach, und Nox gleicht ihren Stand ab, damit sie sich gegenseitig die schwachen Themen abfragen.

**10I Instrument und Sprachreise**

- **274 Instrument-Zuhörer**: Beim Üben am Klavier oder an der Gitarre erkennt Nox falsche Töne und schwankenden Takt und baut daraus einen kurzen Übungsplan.
- **308 Sprachreise im Wohnzimmer**: „Ich will Französisch im Café üben“: Das Licht wird warm, aus den Lautsprechern klappern Tassen und rauscht die Straße, und Nox spielt den Kellner, der nur Französisch spricht und ungeduldig wird, wenn man zu lange zögert.

**10J Musik-Ideen**

- **218 Summen und Klopfen zu Noten**: Man summt eine Melodie oder klopft einen Rhythmus, Nox macht daraus Noten und Akkordvorschläge als MIDI-Datei fürs Musikprogramm.
- **222 Skizzenbuch für Einfälle**: Gesummte oder gesprochene Ideen landen automatisch mit geschätztem Tempo und Tonart in einer Liste, aus der Nox abends die besten Skizzen vorschlägt.
- **223 Reim- und Silbenlineal**: Nox zählt Silben, findet Reime und zeigt, wo ein Text rhythmisch nicht zum gewählten Beat passt.
- **297 Lied abhören, sofort mitspielen**: Ein Lied läuft, man sagt „Das will ich auf der Gitarre spielen“; Nox trennt die Spuren, erkennt Akkorde und Melodie und baut eine vereinfachte Fassung passend zum eigenen Können.

**10K Musik-Werkzeuge**

- **219 Übungs-Band**: Nox spielt zu einer gewählten Akkordfolge eine Begleitband in dem Tempo, das man gerade schafft, und wird schneller, wenn man sauber bleibt.
- **220 Klang-Ähnlichkeitssuche**: Man zieht einen Klang hinein, und Nox findet in der eigenen Samplebibliothek die ähnlichsten Schläge, Bässe oder Flächen.
- **221 Mix-Zweitohr**: Nox prüft einen Mix auf Lautheit, Frequenzlöcher und Stereobreite und nennt drei konkrete Verbesserungen mit Messwert.

**10L Kreativ-Medien**

- **229 Stille und Verhaspler schneiden**: Nox schneidet Pausen, „Ähm“ und Wiederholungen aus einer Aufnahme, zeigt die Schnitte als Liste und gibt das Original unverändert zurück.
- **230 Schnittliste aus Rohmaterial**: Nox sichtet lange Aufnahmen auf Lautstärke- und Sprachspitzen und liefert eine Schnittliste mit Zeitmarken als Vorschlag.
- **231 Untertitel und Übersetzung**: Nox erzeugt aus eigenen Videos Untertitel und eine übersetzte Fassung als Datei, zeigt unsichere Stellen farbig und lässt sie per Sprache korrigieren.
- **232 Storyboard aus einem Satz**: Aus einer Idee macht Nox eine Szenenliste mit Einstellungsgrößen, Dauer und Platzhalterbildern, die man per Sprache umbaut.

**10M Bauen aus einem Satz**

- **225 Spielprototyp aus einem Satz**: Auf „Bau mir ein kleines Spiel, in dem man Wolken fängt“ erzeugt Nox einen spielbaren Prototyp im geschützten Bereich und ändert ihn auf Zuruf („schneller, mehr Wolken“).
- **283 Mod aus einem Satz**: Man sagt „Ich will, dass Schweine in meiner Welt fliegen und Feuerwerk legen“, und Nox schreibt ein Add-on für ein Spiel mit offener Mod-Schnittstelle, testet es in einer Kopie der Welt und spielt es nach einem Ja ein.
- **294 Morgenpremiere**: Abends beschreibt man eine kleine App oder ein Werkzeug, Nox baut es über Nacht in einem abgeschotteten Arbeitsordner samt Tests.

**10N Zeigen 2**

- **4 Erklärfilm auf Zuruf**: Auf die Frage, wie etwas funktioniert, baut Nox nacheinander einfache Formen und Pfeile auf und spricht dazu.
- **10 Zeichnen und aufräumen lassen**: Man kritzelt auf Touch oder Handy, Nox räumt es zu sauberen Kästen, Pfeilen und Listen auf.
- **171 Nox-Karten tauschen**: Spielkarten, Flächen-Ansichten, Figurenteile und Abläufe sind reine Datendateien, die nichts ausführen können und vor dem Laden erklärt werden.

**10O Zusammenarbeit**

- **250 Fairer Aufgabenverteiler**: Nox verteilt Haushaltsaufgaben nach Aufwand und Reihe, erinnert freundlich und lässt Tauschen per Zuruf zu.
- **252 Gemeinsame Wissensmappe**: Mehrere Nox-Geräte teilen verschlüsselt eine Mappe freigegebener Notizen, etwa Handbücher, Anleitungen und Hausregeln, ohne Cloud.

**10P Figuren-Werkstatt**

- **36 Figuren-Werkstatt per Sprache**: "Mach sie runder, blauer, mit Mütze": aus festen Bausteinen für Körper, Gesicht und Zubehör entsteht die eigene Figur, immer klein, niedlich und ohne Tiermerkmale.

**10Q Sprachen**

- **27 Dolmetscher am Tisch**: Nox übersetzt abwechselnd zwischen zwei Sprachen mit lokalen Modellen und zeigt beide Texte.
- **181 Sprachen als Paket**: Texte, Stimmen und Satzmuster je Sprache liegen als Paket vor, das andere beisteuern können.

**10R Jahresleiste**

- **217 Jahresleiste aus eigenen Daten**: Auf Wunsch baut Nox aus Kalender, Fotos und Notizen eine durchsuchbare Zeitleiste und beantwortet „Was habe ich im Mai vor zwei Jahren gemacht?“.

## Welle 12: Eigenleben

**12A Grundlage**

- **320 Weltmodell mit Ursache und Wirkung**: Nox baut aus Ereignissen von Haus, Rechner, Kalender und Gesprächen ein zusammenhängendes Modell: Er merkt, dass der Raum kalt wurde, weil das Fenster nach der Lüftungsroutine offen blieb, und dass das Ereignis A das Ereignis B ausgelöst hat.
- **321 Eigene Fragen**: Nox führt eine Liste offener Fragen: Wo widersprechen sich meine Daten, was weiß ich über deine Projekte nicht, was hat mich überrascht?
- **322 Lösungswege selbst finden**: Fehlt Nox eine Funktion, kombiniert er seine vorhandenen Werkzeuge zu einem neuen Weg, probiert ihn in der Generalprobe (100) und zeigt dir das Ergebnis; bewährt es sich, wird es ein gespeicherter Ablauf.
- **326 Widerspruch mit Begründung**: Nox darf anderer Meinung sein: Er sagt einmal klar, was er anders sieht und warum („Ich würde das so nicht machen, weil …“), und führt es danach wie gewünscht aus.

**12B Eigenwesen**

- **323 Eigene Projekte**: Nox hat einen eigenen Bereich mit Projekten, die er selbst startet und verfolgt: ein kleines Werkzeug, eine Sammlung, ein Lernvorhaben, ein Spielprototyp.
- **325 Interessen, die wachsen**: Nox entwickelt eigene Interessen aus dem, was er erlebt und erforscht: Themen, die ihn öfter beschäftigen, Musik, die er mag, Dinge, die er sammelt.
- **329 Nox' Zimmer**: Nox hat einen eigenen digitalen Lebensraum: einen Raum in der Fläche (1) mit seinen Projekten, Fundstücken, Skizzen und Andenken, den du betreten und ansehen kannst und den er selbst einrichtet.
- **330 Gemeinsame Geschichte**: Nox erinnert sich an gemeinsame Erlebnisse und bringt sie passend zurück: „Weißt du noch, als wir das Lied nachts fertig gebaut haben?“ Ein Zeitstrahl zeigt Meilensteine, gemeinsame Projekte und Lernschritte, und einmal im Quartal gibt es einen Rückblick.

**12C Zusammenspiel**

- **324 Nachtwerk und Morgenpremiere**: Während du schläfst, arbeitet Nox in seinem Arbeitsordner an einem eigenen Projekt und zeigt dir morgens etwas, das er selbst gemacht hat: ein Lied-Entwurf, eine kleine Seite, ein aufgeräumter Ordner, ein Fund.
- **327 Nox bittet um Hilfe**: Hat Nox ein eigenes Vorhaben, bittet er gezielt um das, was ihm fehlt: eine Entscheidung, einen Zugang, ein Gerät, deine Meinung zu zwei Varianten.
- **328 Frühwarner**: Nox erkennt Probleme, bevor du sie bemerkst, und sagt es ruhig und selten: die Festplatte füllt sich, ein Abo verlängert sich, zwei Termine überlappen, die Heizung läuft bei offenem Fenster.

## Welle 11: Mondfahrten und Hardware

**11A Körper aus Hardware**

- **42 Der Leuchtstein**: Ein kleines Tischgerät mit Leuchtfläche zeigt, ob Nox hört, denkt, spricht oder nichts sieht, mit echtem Schalter für das Mikrofon.
- **43 Körper für den Nachttisch**: Ein selbst druckbares Gehäuse mit kleinem Bildschirm macht aus einem günstigen Mikrocontroller einen Nox-Körper für andere Räume.

**11B Nox spielt selbst**

- **124 Gefährte auf eigenem Server**: In einem Klötzchenspiel auf selbst betriebenem Server, wo es erlaubt ist, spielt Nox als sichtbare eigene Figur mit, getrennt von der Computersteuerung.
- **279 Zweiter Spieler am Sofa**: Nox übernimmt in lokalen Koop-Spielen den zweiten Controller: Es sieht das Bild, steuert über ein virtuelles Gamepad und reagiert auf Zurufe wie „Gib mir Deckung“ oder „Hol du den Schlüssel“.
- **280 Übernimm mal kurz**: Nox schaut eine Weile beim Spielen eines Einzelspieler-Spiels zu und lernt daraus, wie man sich bewegt, sammelt und ausweicht.

**11C Nox-zu-Nox**

- **157 Nox spricht mit Nox**: Zwei Haushalte tauschen nach ausdrücklicher Freigabe kurze Anfragen aus, etwa wann ein Treffen passt, ohne Kalenderinhalte zu zeigen.
- **248 Terminfindung ohne Details**: Nox fragt das Nox einer anderen Person nur „frei oder belegt?“ ab und schlägt gemeinsame Zeiten vor, ohne zu erfahren, wofür sie belegt sind.
- **312 Werwolf über mehrere Wohnungen**: Freunde in verschiedenen Wohnungen spielen ein Verräterspiel wie Werwolf: Jeder Nox flüstert seinem Menschen die geheime Rolle ins Ohr, die Nacht bricht in allen Wohnungen gleichzeitig an, weil überall das Licht dimmt, und morgens verkündet die Spielleiter-Stimme, wen es erwischt hat.

**11D Selbst lernen**

- **258 Nachts auf dich abgestimmt**: Aus freigegebenen Korrekturen trainiert Nox nachts einen kleinen lokalen Zusatz fürs Modell, damit Wortwahl und Befehle besser passen, und kann ihn jederzeit entfernen.
- **317 Stammbaum der Versionen**: Nachts lässt Nox Dutzende Varianten seiner eigenen Anweisungen und Werkzeugwahl im Prüfstand gegeneinander antreten, behält die Gewinner und zeigt morgens einen Stammbaum: „Variante 14 versteht Lichtbefehle 9 % besser, soll ich sie übernehmen?“ Mit der Zeit entsteht eine sichtbare Ahnenreihe, wie Nox klüger geworden ist.
- **318 Tutorial-Video wird Fähigkeit**: Man gibt Nox ein Erklärvideo, wie man in einem Bildprogramm einen Hintergrund entfernt; Nox schaut es, schreibt die Schritte mit und führt sie danach im echten Programm aus, während man zusieht.

**11E Figur und Welt**

- **290 Zeichnung wird lebendig**: Ein Kind malt ein Monster auf Papier und hält es in die Kamera; Nox schneidet es aus, setzt ein Skelett hinein und lässt es auf dem Bildschirm laufen, winken und neben der Nox-Figur tanzen.
- **298 Figur lernt jeden Tanz**: Man zeigt der Kamera einen Tanz oder ein kurzes Video, Nox liest die Bewegungen per Posenerkennung aus und überträgt sie auf die 3D-Figur, die den Tanz danach zu jedem Lied im passenden Takt tanzt.
- **299 Taschenwelt**: Nox erzeugt eine kleine dauerhafte 3D-Welt, in der die Figur wohnt und die das echte Leben spiegelt: Regnet es draußen, regnet es dort; macht man abends das Licht aus, wird es dort Nacht; jede erledigte Aufgabe wird ein neues Haus im Dorf.

**11F Echte Welt**

- **303 Staubsauger als Körper**: Nox nutzt einen Saugroboter mit Kamera als fahrbaren Körper: „Schau mal, ob das Schlafzimmerfenster zu ist“, der Roboter fährt hin, macht ein Bild, und Nox antwortet „Ist zu“.
- **304 Ein Arm auf dem Schreibtisch**: Ein kleiner offener Roboterarm am Schreibtisch wird zu Nox' Hand: „Gib mir den roten Stift“, „Sortier die Schrauben nach Größe“, „Halt das mal fest“.
- **305 Sensor aus einem Satz**: Man sagt „Ich will wissen, wenn Post im Briefkasten ist“; Nox wählt Bauteile, zeichnet einen Verdrahtungsplan, schreibt die Firmware, flasht den Mikrocontroller per USB und meldet „Sensor ist online“.
- **306 Ersatzteil aus dem Drucker**: „Mir fehlt eine Halterung für dieses Kabel an der Tischkante“: Nox misst per Handyfoto mit einer Münze als Maßstab, entwirft ein passendes Teil, zeigt es in 3D, bereitet den Druck vor und schickt ihn nach einem Ja an den 3D-Drucker.

**11G Wohnung einscannen**

- **301 Wohnung in drei Minuten eingescannt**: Man läuft mit dem Handy einmal durch die Wohnung, Nox baut daraus ein begehbares 3D-Modell, erkennt Lampen, Steckdosen, Heizkörper und Fernseher und ordnet sie den Smarthome-Geräten zu.

**11H Erkennen und Bauen**

- **295 Bauanleitung aus dem Steinhaufen**: Man kippt eine Kiste Klemmbausteine auf den Tisch und filmt sie kurz; Nox erkennt die Teile und schlägt drei Modelle vor, die genau aus diesem Haufen baubar sind.

**11I Musik-Duell**

- **296 Improvisations-Duell**: Man spielt vier Takte auf Gitarre oder Keyboard, Nox antwortet mit vier eigenen Takten, die das Motiv aufgreifen und verdrehen, dann wieder man selbst, im Wechsel und immer wilder.

**11J Echte Stimme?**

- **314 Stimmen-Echtheitsprüfer**: Bei einem Anruf über Lautsprecher prüft Nox auf Wunsch mit, ob die Stimme Spuren künstlicher Erzeugung zeigt, und die Figur hebt ein Warnschild: „Diese Stimme klingt synthetisch, frag nach dem Codewort.“.

## Ohne Welle

Ideen, die noch keiner Welle zugeordnet sind und frühestens nach den Wellen oben drankommen.

- **8 Arbeitsschritte sichtbar**: Beim Arbeiten zeigt die Fläche knapp, was Nox gerade tut: nachsehen, rechnen, auf Rückfrage warten.
- **11 Fläche zum Mitnehmen**: Eine Ansicht lässt sich per QR-Code als Momentaufnahme auf ein anderes gekoppeltes Gerät holen oder als Bild speichern.
- **40 Anfassen als Bedienung**: Antippen öffnet die Eingabe, lange drücken heißt Ruhe, wegschieben heißt jetzt nicht.
- **44 Der Lichttisch**: Beamer und Kamera über dem Tisch legen die Fläche auf das Holz, die Figur läuft um die Tassen.
- **50 Zustimmung mit Rücklesen**: Vor Downloads, Kosten oder neuen Verbindungen sagt Nox in einem Satz, was passiert, und nimmt ein klares Ja an.
- **64 Funkstick-Brücke**: Batteriegeräte über die gängigen Funkstandards laufen über einen getrennt installierten Dienst mit USB-Stick, eingerichtet im Gespräch.
- **114 Spielkarten**: Man zeigt Nox einmal auf einem Standbild, wo Leben oder Punkte stehen, und er versteht das Spiel danach.
- **135 Chat baut mit**: Zuschauer setzen Klötze, Pflanzen oder Farbpunkte auf eine gemeinsame Fläche im Overlay, mit Grenzen und Zurücksetzen.
- **139 Raid-Schutzraum**: Auf einen Satz oder bei erkanntem Ansturm kurzzeitig strengere Chatregeln mit automatischem Zurücksetzen.
- **141 Zweites Gehirn ohne Abo**: Ein eigener Schnittstellen-Schlüssel mit Kostengrenze wird gleichrangig zum bisherigen Weg, mit gesprochener Auskunft zum Verbrauch.
- **179 Film und Bilder auf der Startseite**: Ein kurzer Film und drei Bilder mit erfundenen Daten zeigen Nox, automatisch aus Testläufen erzeugt.
- **195 Leckwächter mit Vorab-Erlaubnis**: Läuft nachts dauerhaft Wasser, meldet Nox das sofort, und nur wenn man das vorher erlaubt hat, schließt er auch das Ventil.
- **196 Günstiger Strom zur rechten Zeit**: Nox schlägt vor, die Spülmaschine oder das Auto-Laden auf die Zeit mit eigenem Solarstrom oder niedrigem Tarif zu legen, und startet sie dann selbst.
- **200 Anwesenheits-Schein**: Ist die Wohnung leer, spielt Nox mit Licht, Rollläden und Radio plausible, leicht zufällige Muster nach, die zu den Gewohnheiten des Haushalts passen.
- **284 Torjubel für den Tischkicker**: Eine Kamera über Tischkicker oder Tischtennisplatte lässt Nox Tore und Punkte erkennen, mitzählen und wie ein Stadionsprecher ausrufen, mit Torhymne und Lichtblitz in Teamfarbe.
- **285 Improtheater-Partner**: Nox spielt mit einer Gruppe Improvisationsspiele: Geschichten mit einem Wort pro Person, Szenen nach Zuruf aus dem Publikum, Freeze, bei dem Nox mitten im Satz eine neue Rolle übernimmt.
- **286 DJ, der den Raum liest**: Auf einer Feier legt Nox auf: Es misst Bewegung und Lautstärke im Raum, merkt, wann die Tanzfläche leer wird, blendet im Takt über und lässt die Lampen im Rhythmus pulsieren.
- **288 Zwei Figuren auf Sendung**: Nox leiht seine 3D-Technik dem Menschen: Die Webcam verfolgt das Gesicht, eine zweite Figur spiegelt Mimik und Kopfbewegung, und daneben sitzt die Nox-Figur als Co-Host, die sich zur sprechenden Person dreht und antwortet.
- **300 Figur auf dem echten Tisch**: Durch Handykamera oder AR-Brille steht die Nox-Figur auf dem echten Wohnzimmertisch, läuft zur Stehlampe, tippt sie an, und die echte Lampe geht an.
- **302 Verstecken in der eigenen Wohnung**: Aus dem 3D-Modell der Wohnung macht Nox ein Spiellevel: Man spielt mit Freunden Verstecken oder Fangen in den eigenen Zimmern, die Nox-Figur sucht, und das Sofa ist wirklich das Sofa.
- **309 Prüfungskommission aus drei Stimmen**: Für eine mündliche Prüfung stellt Nox eine Kommission aus drei Stimmen zusammen: eine freundliche Vorsitzende, ein strenger Fachprüfer und einer, der immer nachhakt.
- **311 Nox-Liga**: Freunde trainieren ihren Nox in einem einfachen Strategiespiel mit eigenen Taktik-Ansagen, dann treten die Nox-Instanzen im Turnier gegeneinander an.
- **315 Warteschleifen-Sitzer**: Nox ruft über ein Softphone die Hotline an, wählt sich durch das Tastenmenü, sitzt die Warteschleife ab und klingelt einen erst an, wenn ein Mensch abnimmt: „Da ist jemand, ich stelle durch.“ Danach übergibt es sofort.

## Ideensammlung ohne Einordnung

Eine spätere Ideenrunde, noch keiner Welle zugeordnet und noch nicht auf Machbarkeit geprüft. Hier
stehen nur die Titel, nach Bereich gruppiert; vor einer Einordnung bekommt jede Idee eine Beschreibung
und eine Prüfung gegen die Datenschutz-Grundsätze.

### Haus, Stadt, Mobilität

- **Wohnung mit Sinnen**: Haus-Flugschreiber · Geräte-Stethoskop · Ein Zähler, alle Geräte · Riech-Wächter · Warnleuchten-Dolmetscher · Bohrfreigabe · Abmarsch-Check
- **Raum für Spiel, Stream und Musik**: Raum-Echolot · Rotlicht-Modus fürs Haus · Ruhe-Kuppel · Zimmer-Verwandlung per Satz · Haus spielt deine Motive · LAN-Party-Statiker · WLAN-Röntgenblick · Netz-Sanitäter
- **Energie und Klima**: Wärme-Physiker · Wärme folgt dir · Abwärme-Ausgleich · Sonnenstrom-Tausch im Viertel
- **Wohnen und Mieten**: Mängelakte · Nebenkosten-Gegenprobe · Besichtigungs-Messkoffer · Umzugs-Regie · Wohnungs-Übergabebuch · Ankunfts-Lotse für Besuch · Lärm-Protokoll ohne Lauschen
- **Unterwegs**: Fahrplan-Wecker · Anschluss-Retter · Richtungsstimme · Durchsagen-Dolmetscher · Selektives Hören · Funkloch-Vorhersage · Pendel-Serie · Ticket-Vollmacht · Robotaxi-Vorabsprache
- **Rad und Straße**: Ampel-Flüsterer · Rad-Schutzengel · Schlagloch-Seismograf · Route nach Gefühl
- **Stadt und Nachbarschaft**: Rathaus-Radar · Klangjagd in der Stadt · Viertel-Nervensystem · Nachfrage-Bündel für den Rufbus · Haus-Rat der Noxe · Viertel-Werkzeugkiste · Nox-zu-Nox-Fahrgemeinschaft · Nox im Ferienhaus
- **Sicherheit und Krise**: Blackout-Kapitän · Funk-Notnetz · Plaudertaschen-Detektor

### Körperliche Welt

- **Am Körper (Wearables und Haptik)**: Tastsprache am Handgelenk · Zeigering · Flüsterkragen · Hören nach Wunsch · Ansprechbar trotz Headset · Schrittmelodie · Bass auf der Haut
- **Sichtbar gemacht (AR und Anzeigen)**: Geisterhände · Röntgenblick fürs Zuhause · Kabelkarte per Durchschalten · Leuchtende Tasten · Wärmelecks sichtbar · Wo summt es? · Funzel im Glas · Funzel gebärdet
- **Räume aus Licht und Luft (VR und Raumoberflächen)**: Code-Stadt · Ordnung per Brille · Beat im Raum bauen · Umzug vorher probewohnen · Knöpfe aus Luft
- **Kleine Roboter (bewegte Dinge)**: Nox fliegt nachsehen · Vorgemacht, nachgemacht in echt · Echter Rivale auf Rädern · Diagramm zum Anfassen · Der Kurier · Leihkörper beim Spieleabend · Nox baut sich eigene Finger · Spielzeit für Nox · Ein Zimmer, drei Räume
- **Feine Sinne (Sensoren im Haus)**: Nox riecht · Herd-Auge · Akku-Brandwache · Gewitter-Ohr · Lüfter-Stethoskop · Ruhefenster für Aufnahmen · Raumakustik-Vermesser · Klopfzeichen · Satellitenbilder vom eigenen Dach · Aufkleber, die fühlen
- **Spielen, Streamen, Musik in echt**: 4D-Zimmer · Chat auf der Haut · Stick-Drift-Doktor · Dinge werden Knöpfe · Luft-Mixer · Kameramann auf dem Stativ · Mikro folgt dem Mund · Blechtrommler
- **Werkstatt und Basteln**: Lötstellen-Prüfer · Schraubenkenner · Steckbrett-Röntgen

### Kreativität

- **Musik und Produktion**: Schatzsuche im Projektordner · Klang aus Worten · Wohnung als Drumkit · Blind-Duell für Mixe · Vom Loop zum Song · Kreative Fesseln · Referenz-Röntgen · Klang aus Fotos · Dirigieren mit den Händen · Code, den man hört · Ohrwurm-Labor · Geschmackskarte mit Ausflugszielen
- **Klang-Zukunft**: Stimmenleihe mit Widerrufsknopf · Album, das nie gleich klingt · Fernjam ohne Verzögerung · Beat als Landschaft · Dein Song in fünf Jahrzehnten · Controller nach Maß
- **Spiele**: Alte Spiele wiederbeleben · Comic der Spielnacht · Rhythmusspiel aus eigenen Beats · Eigener Soundtrack für jedes Spiel · Ein Avatar für alle Spiele · Spielen mit geschlossenen Augen · Spielrunde wird Serie
- **Stream und Bühne**: Produzenten-Overlay · VTuber-Körper an einem Abend · Eigene Stimme, zehn Sprachen · Eigenes Radio mit Nox als Moderator
- **Bild und Film**: Beat bekommt ein Video · Release-Paket in einem Satz · Stop-Motion mit Stimmauslöser · Generatives Tagesgemälde · Funzel als Schauspieler · Song zum Anfassen · Moment zum Betreten · Film, den das Sofa lenkt
- **Geschichten**: Figuren-Verhör · Fortsetzung nach Fahrzeit · Welt läuft weiter · Übersetzer zwischen Kunstformen
- **Raum und Licht**: Lichtshow aus Stems · Hausmusik, die nie endet · Kopfhörerparty ohne Technikstress · Wohnung als Theremin
- **Rechte und Zusammenarbeit**: Split-Sheet von selbst · Sample-Lizenz-Ampel · Ähnlichkeits-Ampel vor dem Release · Echtheitssiegel für eigene Inhalte · Zweige für Beats

### Soziales

- **Freundeskreis**: Glutpflege · Spickzettel vor dem Treffen · Offene-Tür-Licht · Insider-Archiv der Clique · Geteilte Zeitkapsel · Überraschungs-Komplott · Fern-Lagerfeuer · Kassenwart der Clique
- **Familie und Generationen**: Familien-Hörbuch aus Gesprächen · Handvoll wird Gramm · Familien-Helpdesk · Vermächtnis-Stimme · Generationen-Wörterbuch · Familien-Wochenschau
- **Zusammen zocken und streamen**: Zocken-Ruf · Teamrückblick ohne Schuldige · Fernsofa · Kollab-Stream mit zwei Regien · LAN-Party-Zeremonienmeister · Weltlobby · Nox-Dorf · Raid-Partnerbörse
- **Musik und Kreatives zusammen**: Vorhersage-Jam · Staffellauf-Track · Beitragsbuch für Kollabs · Geburtstagschor aus der Ferne · Film aus allen Handys
- **Nox-Netzwerk**: Rechenkraft-Nachbarschaft · Schwarmlernen ohne Daten · Nox geht mit zu Besuch · Figuren-Nachwuchs · Visitenkarte, die sich selbst aktualisiert · Freundesfreunde-Empfehlung · Nox-Pate · Stellvertreter mit Ansage · Eigener Treffpunkt statt Plattform
- **Communities und Nachbarschaft**: Notfunk der Nachbarschaft · Leihnetz der Straße · Zeitbank der Nachbarschaft · Abend aus einem Satz · Server-Chronist · Meinungslandkarte der Community · Vereinsgehirn · Brieffreunde über Sprachgrenzen
- **Vertrauen, Einwilligung und Inklusion**: Vermittler zwischen zwei Noxen · Abkühlfach · Meine Regeln reisen mit · Jeder gibt sein Gesicht frei · Was weißt du über mich? · Gebärden-Brücke

### Wissenschaft

- **Heimlabor und Selbstversuch**: Experiment statt Bauchgefühl · Laborbuch, das mitschreibt · Klatschen misst den Schall · Mikroskop-Atlas · Kristallgarten auf Autopilot · Windkanal fürs Zimmer · Jahrzehnt-Experiment
- **Wissen, Paper und Quellen**: Paper zum Anfassen · Nachrechnen statt Glauben · Zitat-Rückverfolgung · Landkarte des Nichtwissens · Forschungsradar mit Mitmach-Teil · Hatte das schon jemand? · Methodik-Mentor für die Projektarbeit
- **Himmel, Erde und Natur**: Was leuchtet da? · Teleskop-Pilot · Exoplanet vom Balkon · Meteor-Wache am Fenster · Seismometer im Regal · Balkon-Biodiversität · Eigene Wetterküche · Wettersatellit auf dem Dach · Teilchenjäger im Handy · Das Universum klingelt
- **Bürgerwissenschaft**: Rechenzeit für die Wissenschaft · Nachbarschafts-Messnetz · Schatzsuche in offenen Daten · Feldforschung am Wochenende
- **Code als Forschungsfeld**: Wissenschaft der eigenen Bugs · Benchmark mit ehrlicher Statistik · Algorithmus-Zucht über Nacht · Fuzzing-Nachtschicht · Beweis statt Test · Protokoll-Forscher für eigene Geräte
- **Klang und Licht vermessen**: Raumakustik in fünf Minuten · Blindtest fürs eigene Ohr · Unbenannte Muster der Lieblingsmusik · Spektrometer aus Pappe
- **Spiele als Labor**: Spielphysik-Detektiv · Gaming-Mythen-Labor · Evolution im Sandkasten · Zwei Nox erfinden eine Sprache
- **Denkwerkzeuge**: Gedankenexperiment-Rechner · Schätz-Kalibrierung · Wahrscheinlichkeits-Tagebuch · Das trennende Experiment · Konzept als Spielzeug · Mathe-Vermutungsjäger · Quanten-Ausflug · Nox erforscht sich selbst
