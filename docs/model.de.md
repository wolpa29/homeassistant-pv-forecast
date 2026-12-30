# Das richtige PV-Modell wählen

[Zur Einrichtung](README.de.md) · [English](model.md)

Ich nutze **Aus meiner PV-Erzeugung lernen**. Für den Start reichen Sonne und Wetter. Sobald Messwerte vorliegen, lernt die Prognose direkt in Home Assistant.

| Modell | Wofür es sich eignet |
| --- | --- |
| **Aus meiner PV-Erzeugung lernen** | Berücksichtigt Modulwinkel und Wechselrichtergrenze. Der neue Carport kann direkt starten, während das Dach schon aus früheren Daten lernt. |
| **Beispielmodell anpassen** | Rechnet die Prognose einer Beispielanlage mit 8.960 W auf deine Modulleistung um. Gut zum Ausprobieren. Verschattung und Ausrichtung können bei dir anders sein. |
| **Eigenes Modell laden** | Nutzt ein XGBoost-Modell, das du [auf einem anderen Rechner trainierst](../tools/README.md). Dafür brauchst du Viertelstundenwerte. |

Beim Update bleibt dein bisheriges Modell aktiv. Du kannst für alle Modelle einen Leistungssensor hinterlegen. Beide XGBoost-Varianten verwenden die Messwerte nur zum Vergleich.

## Lernen einrichten

Öffne **Konfigurieren → Standort und Modell → Aus meiner PV-Erzeugung lernen**. Bei weiteren Anlagen findest du die Einstellung im Menü der jeweiligen Anlage.

1. Gib die Ausrichtung von Norden im Uhrzeigersinn und die Neigung zur Waagerechten ein. Flache Module haben 0° Neigung. Deine Winkel bleiben beim Lernen erhalten.
2. Trage unter **Gesamte Modulleistung** die Nennleistung in Watt ein. Bei 6 kWp und einem Wechselrichter mit 5 kW gibst du **6000** ein und setzt die **Leistungsgrenze des Wechselrichters** auf **5000**. Bei **0** gilt die Modulleistung.
3. Wähle als **Sensor für die PV-Leistung** die erzeugte Wechselstromleistung in **W oder kW**. Ein kWh-Zähler misst Energie, die Netzeinspeisung nur den Überschuss.

Erscheint **Aufzeichnung prüfen**, sieh nach, ob der [Recorder](https://www.home-assistant.io/integrations/recorder/) aktiv ist, den Sensor erfasst und dessen Zustandsklasse `measurement` ist. Du kannst einen anderen Sensor wählen oder deine Auswahl behalten. Neue Sensoren brauchen Zeit, bis Stundenwerte vorliegen.

### Zwei Dachflächen an einem Wechselrichter

Bei 6 kWp Ost und 4 kWp West würde ich **eine** Anlage mit dem gemeinsamen Leistungssensor einrichten. Hier ein Beispiel mit je 35° Neigung.

| Eingabe | Modulleistung | Ausrichtung | Neigung |
| --- | ---: | ---: | ---: |
| Hauptfelder · Gesamtleistung und Winkel der ersten Fläche | 10000 W | 90° | 35° |
| **Zweite Dachfläche am selben Wechselrichter** | 4000 W | 270° | 35° |

Für die erste Dachfläche bleiben 6000 W. Das Modell berechnet die Einstrahlung je Seite, addiert die Leistung beider Flächen und berücksichtigt dann die gemeinsame Wechselrichtergrenze. Leere alle drei Zusatzfelder, um die zweite Fläche zu entfernen. Bei getrennten Wechselrichtern mit eigenen Sensoren kannst du [zwei Anlagen anlegen](README.de.md#2-anlagen-einrichten).

## So lernt die Prognose

1. **Mit Physik starten.** Das Modell nutzt Sonnenstand, Modulwinkel, Einstrahlung, Temperatur und Wind. Es kombiniert das gewählte Wettermodell mit GFS Global. Wählst du GFS Global, kommt ECMWF IFS 0,25° dazu.
2. **Messwerte zuordnen.** PV Forecast verknüpft bis zu 366 Tage stündlicher Messwerte mit früheren Wettervorhersagen von [Open-Meteo Previous Runs](https://open-meteo.com/en/docs/previous-runs-api) mit rund 24 Stunden Vorlauf. Die verfügbare Zeitspanne hängt von Sensor, Standort und Wettermodell ab.
3. **Korrekturen prüfen.** Eine Ridge-Regression lernt wiederkehrende Abweichungen. Die Methode der nächsten Nachbarn sucht frühere Stunden mit ähnlichem Sonnenstand und Wetter. Beide berücksichtigen die Wechselrichtergrenze. PV Forecast vergleicht sie mit der physikalischen Prognose an späteren Tagen, die beim Training außen vor blieben. Bei zu wenig Daten bleibt die physikalische Prognose.
4. **Gewichte anpassen.** Jeder vollständige Tag kann ins nächste Training einfließen. Sobald genügend Vergleiche vorliegen, passt es die Gewichtung für heute und morgen getrennt an. Schaltet der Wechselrichter nachts ab, darf die Messreihe dort Lücken haben. Fehlende Tageslichtstunden schließen den Tag weiter aus.

**Wie stark zählen ältere Messwerte?** Die Gewichtung hat standardmäßig eine Halbwertszeit von 60 Tagen. Bei genügend älteren Daten prüft PV Forecast je Wetterquelle in zwei getrennten Wochen, ob 120 Tage durchgehend bessere Ergebnisse liefern. Nur dann wechselt die Gewichtung. Die jüngsten 28 nutzbaren Tage langer Messreihen bleiben für den Methodenvergleich reserviert.

Für die **Live-Prognose** nutzt das Modell drei aufeinanderfolgende Fünfminutenwerte aus dem Recorder. Ihr Einfluss klingt über 90 Minuten ab. Bei zu alten Werten, Lücken oder zu wenig Licht bleibt die ursprüngliche Kurve bestehen.

**Wenig Ertrag bei Kälte** kann nach zwei Tagen mit ausreichend vorhergesagter Sonne zu einem vorübergehenden Abschlag führen. Schnee, Verschattung und technische Ausfälle können dabei ähnlich aussehen. Die Karte zeigt die Korrektur an.

## InfluxDB optional

Meist reicht der Recorder. Falls du die Leistung deiner Wechselrichter auch in [InfluxDB](https://www.home-assistant.io/integrations/influxdb/) speicherst, kannst du PV Forecast einen eigenen Lesezugang geben. Eine Verbindung gilt für alle lernenden Anlagen.

1. Öffne **PV Forecast → Konfigurieren → InfluxDB**. Wähle die Version und gib die Server-URL ein, etwa `https://influx.example.org:8086`. Nutze möglichst HTTPS. Zugangsdaten gehören in die eigenen Felder.
2. Für **1.x** brauchst du den Datenbanknamen, einen eigenen Benutzer mit reinen Leserechten und sein Passwort. Für **2.x** brauchst du Organisation, Bucket und ein Token, das nur diesen Bucket lesen darf.
3. Lass **Measurement (Messreihe)** leer, wenn die Messreihen wie die Sensoreinheit heißen (`W` oder `kW`). Sonst trägst du den Namen der Messreihe ein. Bei gemischten Einheiten wählst du unter **Einheit filtern** das Tag `unit_of_measurement` oder das Feld `unit_of_measurement_str`.
4. Beim Speichern prüft PV Forecast den Lesezugriff. Wähle nach dem nächsten Training auf der Hauptkarte eine Anlage. **InfluxDB · 120 h** bedeutet 120 nutzbare Stunden. Steht dort **Zurzeit nur Recorder**, prüfe Messreihe, Sensor und Einheit.

Die Abfrage erwartet Zahlen im Feld `value` und die Tags `domain=sensor` und `entity_id` ohne das Präfix `sensor.`. Zwölf Fünfminutenwerte können eine fehlende Trainingsstunde ergänzen oder die Leistung auf vier Viertelstunden verteilen. Bei Stundenwerten hat der Recorder Vorrang. Er liefert auch die Messungen für die kurzfristige Korrektur, das Diagramm und die Tagesvergleiche.

**Update von 0.9.1?** Der Recorder läuft weiter. Für die Fünfminutenwerte richtest du InfluxDB hier einmal neu ein. PV Forecast speichert die Verbindung im eigenen Eintrag und übernimmt keine Zugangsdaten aus anderen Integrationen. Gib Passwort oder Token bei Änderungen erneut ein. Mit **Nur Recorder** entfernst du den Zugang aus PV Forecast.

## Wie gut passt die Prognose?

Unter **Verlauf** siehst du bis zu 60 abgeschlossene Tage. Wähle **Am selben Tag** oder **Am Vortag**. Es zählt jeweils die erste vollständige Prognose. Live-Korrekturen ändern diesen Vergleich nicht. Frühere Wetterprognosen helfen beim Training. Sie können keine damals fehlenden PV-Prognosen nachliefern.

Ein Beispiel mit **20 kWh** Ertrag, **18 kWh** Prognose und **15 kWh** Ertrag am Vortag.

| Schätzung | Abweichung | Abweichung vom Ist |
| --- | ---: | ---: |
| Prognose | −2 kWh | −10 % |
| Bei Ertrag wie am Vortag | −5 kWh | −25 % |

Die zweite Zeile erscheint, wenn für den Vortag ein Messwert vorliegt. Bei 0 kWh entfällt die Prozentangabe. Beim mittleren absoluten Fehler zählen −2 kWh als 2 kWh.

Korrigierst du die Neigung oder die Wechselrichtergrenze, bleiben die Vergleiche für denselben Sensor erhalten. Änderst du in Home Assistant die Entity-ID eines registrierten Messsensors, übernimmt die laufende Integration den neuen Namen. Ein anderer Sensor bekommt einen eigenen Verlauf.

Im Energie-Dashboard wählst du PV Forecast einmal für den ganzen Standort. Bei einem Wetterabruf ergänzt die Integration die schon gespeicherten Viertelstunden des Tages, sofern alle Anlagen dafür Werte haben. Der gemessene Solarertrag kommt weiter von deinem Zähler.

## Modell wechseln

1. Kopiere `model.json` und `features.json` aus demselben Training in einen neuen Ordner wie `/config/pv_forecast_planner/models/dach/`. Außerhalb des Integrationsordners bleiben die Dateien beim Update erhalten.
2. Öffne **Konfigurieren → Standort und Modell → Eigenes Modell laden**. Gib den vollständigen Pfad an und übernimm Standort, Zeitzone und Winkel aus dem Training.
3. Wähle unter **Prognose und Aktualisierung** das zweite Wettermodell aus dem Training und aktualisiere die Prognose.

Die Integration prüft beide Dateien lokal. Bei neuen Exporten erkennt eine Prüfsumme vertauschte Modelldateien. Home Assistant wertet numerische XGBoost-Bäume mit einem Zielwert und `reg:squarederror` in 32-Bit-Genauigkeit aus. XGBoost brauchst du nur auf dem Trainingsrechner.

## Merkmale und Zeitbezug

Diese Formate gelten für das Beispielmodell und importierte XGBoost-Modelle.

| Merkmal | Schema 1 mit Beispielmodell | Schema 2 |
| --- | --- | --- |
| `feature_schema_version` in `features.json` | fehlt oder 1 | 2 |
| Modulwinkel | intern für das Sonnenmodell | zusätzlich an [Open-Meteo](https://open-meteo.com/en/docs) mit umgerechnetem Azimut |
| Strahlung und Sonnenscheindauer | bisherige Zeitzuordnung | Intervall bis 10:15 gehört zum Block ab 10:00 |
| Fehlende optionale Wetterwerte | 0 | XGBoost nutzt den trainierten Standardzweig |

Für Schema 2 beide Wetterdateien neu laden, den Datensatz neu erstellen und das Modell neu trainieren. Nur die Versionsnummer zu ändern verfälscht das Ergebnis.

**Datenschutz** · Das lernende Modell trainiert in Home Assistant. Open-Meteo erhält Standortkoordinaten, Wettergrößen, Zeitraum und Wettermodell. Die Messwerte deiner Wechselrichter bleiben von den Wetterabfragen getrennt.

## Zeitfenster und Ausfälle

- Ein Punkt beschreibt die mittlere Leistung für 15 Minuten ab seinem Zeitstempel. Von 10:07 bis 10:15 ergeben 3.000 W noch 0,4 kWh.
- „Heute“ und „Morgen“ richten sich nach der Anlagenzeitzone. Ein Tag in Wien kann 23 oder 25 Stunden haben. „Nächste 24 Stunden“ bleibt ein gleitendes Fenster mit genau 24 Stunden.
- Das lernende Modell verteilt jeden Stundenwert auf vier Viertelstunden und kann mit einer Wetterquelle weiterrechnen. XGBoost braucht von beiden Modellen horizontale und geneigte Globalstrahlung. Bei höchstens −5° Sonnenhöhe am Blockbeginn setzt es die Leistung auf 0 W.
- Fehlen Pflichtwerte, endet die Kurve. Ohne aktuellen Block schlägt der Abruf fehl. Teilweise abgedeckte Zeitfenster haben keinen Energiewert. Eine gespeicherte Reihe verfällt spätestens nach 26 Stunden.
