# <img src="../brand/icon.png" width="38" alt=""> PV Forecast

Home Assistant ab 2026.12 · [English](../README.md) · [Sensoren und Beispiele](reference.md)

Seit ich auch am Carport Module habe, will ich wissen, wie viel Strom Dach und Carport einzeln und zusammen liefern werden. Dafür habe ich PV Forecast gebaut. Auf Wunsch lernt die Prognose aus deinen Messwerten.

<p align="center">
  <img src="../assets/card-de.png" width="430" alt="PV Forecast mit den Ansichten Gesamt, Dach und Carport">
  <br><sub>Wechsle die Anlage oder ziehe über die Kurve, um eine Viertelstunde anzusehen.</sub>
</p>

## 1. Installieren

<!-- ha-marketplace:exclude-start -->
[![In HACS öffnen](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=wolpa29&repository=homeassistant-pv-forecast&category=integration)
[![Im Home Assistant Marketplace öffnen](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=wolpa29&repository=homeassistant-pv-forecast&category=integration)
<!-- ha-marketplace:exclude-end -->

Wähle einen der beiden Wege und nutze ihn auch für Updates.

- **HACS** · Suche nach **PV Forecast** und wähle **Herunterladen**.
- **Marketplace** · Öffne **PV Forecast** und wähle **Installieren**. Verbinde bei Bedarf GitHub.

**Starte Home Assistant neu.** Falls die Ersteinrichtung nicht automatisch startet, öffne **Einstellungen → Geräte & Dienste → Integration hinzufügen → PV Forecast**.

**Schon installiert?** Behalte deinen Eintrag. Hast du InfluxDB schon vor 0.9.2 genutzt, [richte den Lesezugang einmal neu ein](model.de.md#influxdb-optional). Der Recorder läuft weiter. Nutzt du noch den alten Planer oder die zweite Prognose? Lies zuerst die [Hinweise zum Update](reference.md#updating).

## 2. Anlagen einrichten

Prüfe Standort und Zeitzone. Gib der ersten Anlage einen Namen und trage Ausrichtung, Neigung zur Waagerechten und gesamte Modulleistung in Watt ein.

| Beispiel | Modulleistung | Ausrichtung | Neigung |
| --- | ---: | --- | ---: |
| Dach | 6.000 W | 180° Süd | 35° |
| Carport | 3.000 W | 90° Ost | 10° |

Ich würde mit **Aus meiner PV-Erzeugung lernen** starten. Dafür reichen am ersten Tag Sonnenstand, Wetter und Modulwinkel. Alternativ kannst du **Beispielmodell anpassen** oder [dein eigenes XGBoost-Modell laden](model.de.md#modell-wechseln).

- **Getrennte Wechselrichter** · Ergänze den Carport unter **PV Forecast → PV-Anlage hinzufügen**. Wähle pro Anlage einen eigenen Leistungssensor.
- **Zwei Dachflächen am selben Wechselrichter** · Lege eine Anlage an. Bei 6 kWp Ost und 4 kWp West gibst du zuerst die Winkel der Ostseite und insgesamt **10000 W** ein. Öffne **Zweite Dachfläche am selben Wechselrichter**. Trage dort **4000 W** und die Winkel der Westseite ein. Wähle den gemeinsamen Sensor einmal aus.

Unter **Konfigurieren → Prognose und Aktualisierung** wählst du **1 bis 7 Kalendertage** inklusive heute. Ich nutze **2 Tage** und lasse das Wetter alle **3 Stunden** aktualisieren.

## 3. Home Assistant lernen lassen

Wähle unter **Konfigurieren → Standort und Modell** die gemessene Wechselstromleistung des Wechselrichters in **W oder kW**. Das Modell nutzt die Stundenwerte des Recorders und lernt aus abgeschlossenen Tagen.

Erscheint **Aufzeichnung prüfen**, sieh nach, ob der Recorder den Sensor erfasst und seine Zustandsklasse `measurement` ist. Du kannst den Sensor trotzdem verwenden oder das Feld für eine Prognose ohne Messwerte leer lassen.

**Optional · Fünfminutenwerte aus InfluxDB**

- **InfluxDB 2.x** · Behalte deinen Benutzer. Erstelle unter **Load Data → API Tokens** ein eigenes Token für PV Forecast. Wähle nur **Read** für den Bucket mit deinen PV-Daten.
- **InfluxDB 1.x** · Lege einen Benutzer mit Leserechten nur für die PV-Datenbank an.

Öffne **PV Forecast → Konfigurieren → InfluxDB**, wähle die Version und gib die Server-URL ein. Bei 2.x ergänzt du Organisation, Bucket und Token. [Zur Anleitung](model.de.md#influxdb-optional)

## 4. Eine Karte hinzufügen

Lade das Dashboard neu. Öffne **Dashboard bearbeiten → Karte hinzufügen → Kartenauswahl**. Suche nach **PV Forecast**, wähle eine Karte und speichere sie.

| Karte | Wofür ich sie nutze |
| --- | --- |
| **PV Forecast** | Tagesertrag, Anlagenwechsel und [Vergleich mit früheren Prognosen](../assets/history-de.png) |
| **PV Forecast · Diagramm** | Links die große Gesamtansicht, daneben je ein kompaktes Diagramm für Dach und Carport |
| **PV Forecast · Werte** | Aktuelle Werte in einer Zeile auf dem Handy |

<p align="center">
  <img src="images/compact-de.png" width="430" alt="PV-Leistung, Prognose, Batterie und Netzbezug in einer Zeile">
  <br><sub>Groß mit Batterie und Netzbezug · Kompakt · Nur Werte</sub>
</p>

Wähle im Diagramm unter **PV-Anlage** die Ansicht **Gesamt** oder eine einzelne Anlage. **Vergangenheit** und **Zukunft** stehen jeweils auf 24 Stunden. Bis zu 168 Stunden sind möglich. Mit 0 blendest du eine Seite aus. Die Vorschau reicht so weit, wie Daten vorliegen.

- **Gelb** zeigt die gemessene PV-Leistung, **Blau** die Live-Prognose. Aktuelle Messwerte können die nächsten 90 Minuten verändern.
- **Grün** zeigt den Ladestand in %. Wähle unter **Batterie** den Hauptsensor von [Battery SoC Forecast](https://github.com/wolpa29/homeassistant-battery-forecast) für Ladestand und Prognose. Nutzt du einen eigenen Ladestandssensor, ergänze den Prognosesensor unter **Batterieprognose**.
- **Rosa** zeigt den Netzbezug. Wähle einen Sensor in W oder kW, der bei Einspeisung null anzeigt.

Unter **Verlauf** vergleicht die Hauptkarte die erste gespeicherte Prognose mit dem Ertrag. Bei 18 kWh Prognose und 20 kWh Erzeugung sind das **−2 kWh (−10 %)**. Du siehst auch, wie gut der Ertrag vom Vortag als Schätzung gewesen wäre.

In Battery SoC Forecast wählst du **Prognoseleistung** für den gesamten Standort. Im [Energie-Dashboard](reference.md#energy-dashboard) wählst du PV Forecast einmal für den ganzen Standort. Dein Zähler für den gemessenen Solarertrag bleibt erhalten.

Das Training läuft in Home Assistant. [Open-Meteo](https://open-meteo.com/) erhält für Wetterabfragen die Standortkoordinaten und bei manchen importierten Modellen auch die Modulwinkel.

[Manuelle Installation](reference.md#manual-installation) · [Karten-YAML](reference.md#dashboards) · [So lernt die Prognose](model.de.md) · [XGBoost trainieren](../tools/README.md)

## Lizenz und Beiträge

Copyright © 2026 Paul Wolfmajer. Veröffentlicht unter der [GNU General Public License, nur Version 3](../LICENSE), ohne Gewährleistung. [Frühere MIT-Versionen und Quellen](../custom_components/pv_forecast_planner/NOTICE.txt).

Wenn du die Integration verbesserst, freue ich mich, wenn du deine Änderungen öffentlich teilst oder einen Pull Request schickst. So können auch andere davon profitieren. Das ist freiwillig.
