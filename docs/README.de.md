# PV Forecast

Home Assistant ab 2026.12 · [English](../README.md) · [Sensoren und Beispiele](reference.md)

Zu meiner PV-Anlage auf dem Dach ist ein Carport dazugekommen. Ich wollte auf einen Blick sehen, wie viel Strom jede Anlage voraussichtlich liefert und was insgesamt zusammenkommt.

<p align="center">
  <img src="../assets/card-de.png" width="430" alt="Solarprognose mit den Ansichten Gesamt, Dach und Carport sowie einer vorsichtigen Schätzung">
  <br><sub>Beispieltag · Wechsle zwischen Gesamt, Dach und Carport. Ziehe über die Kurve, um eine Viertelstunde anzusehen.</sub>
</p>

**Du nutzt schon PV Forecast Planner?** Aktualisiere den vorhandenen Eintrag. Deine bisherigen Sensoren zeigen anschließend die Summe. Bei 0.2.x entfällt der Lastplan. [Prüfe vor dem Update ausstehende Abschaltungen.](reference.md#upgrading-from-02x)

## 1. Installieren

[![Im Home Assistant Marketplace öffnen](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=wolpa29&repository=homeassistant-pv-forecast&category=integration)

Wähle **Installieren** und verbinde bei Bedarf GitHub. Du kannst auch unter **Einstellungen → Marketplace** [diesen GitHub-Link](https://github.com/wolpa29/homeassistant-pv-forecast) hinzufügen. Wähle als Typ **Integration**.

Starte Home Assistant neu. Falls sich die Einrichtung nicht öffnet, gehe zu **Einstellungen → Geräte & Dienste → Integration hinzufügen → PV Forecast**.

## 2. Die erste Anlage einrichten

Prüfe Standort und Zeitzone. Nenne die erste Anlage **Dach** und wähle **Beispielmodell anpassen**. Trage nur die Spitzenleistung des Dachs ein. Für 6 kWp sind das **6000** Watt.

Zum Einstieg reichen **2 Tage** und ein Wetterabruf alle **3 Stunden**. Bei einem Faktor von **0,90** zeigt die gestrichelte Linie für 4 kW erwartete Leistung vorsichtige 3,6 kW an. Der tatsächliche Wert kann niedriger sein.

## 3. Carport oder weitere Dachfläche hinzufügen

Gehe zu **Einstellungen → Geräte & Dienste → PV Forecast → PV-Anlage hinzufügen**. Jede Anlage bekommt ihr eigenes Modell, ihre Ausrichtung und Leistung. So könnte das aussehen.

| Anlage | Spitzenleistung | Ausrichtung | Neigung |
| --- | ---: | --- | ---: |
| Dach | 6.000 W | 180° Süd | 35° |
| Carport | 3.000 W | 90° Ost | 10° |

Zähle jedes Modul nur einmal. Falls dein altes Modell beide Anlagen zusammen abbildet, verwende für die Einzelprognosen getrennte Modelle oder passe das Beispielmodell je Anlage an. Die erste Anlage kannst du unter **Konfigurieren → Standort und Modell** umbenennen.

## 4. Karte hinzufügen

Lade die Seite neu. Wähle **Dashboard bearbeiten → Karte hinzufügen → PV Forecast**. Nimm **Leistung** für die durchgezogene und **Vorsichtige Prognoseleistung** für die gestrichelte Linie. Ab zwei Anlagen erscheint die Auswahl auf der Karte.

Für [Battery SoC Forecast](https://github.com/wolpa29/homeassistant-battery-forecast) wählst du einen Leistungssensor der **Gesamtprognose**. Im Energie-Dashboard bleibt der gemessene Solarertrag erhalten. Wähle PV Forecast einmal für den gesamten Standort aus.

Die Berechnung läuft lokal. [Open-Meteo](https://open-meteo.com/) erhält für das Wetter den Standort und bei neueren Modellen die Modulwinkel.

[Manuelle Installation](reference.md#manual-installation) · [Karten-YAML](reference.md#dashboards) · [Eigenes Modell](model.de.md)
