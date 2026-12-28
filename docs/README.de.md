# PV Forecast Planner

Home Assistant ab 2026.12 · [English](../README.md) · [Sensoren und Beispiele](reference.md)

Wie viel Strom kommt heute noch vom Dach? Und wann liefert die Anlage am meisten? Ich wollte beides auf einer Karte sehen. Home Assistant berechnet die Prognose lokal mit Wetterdaten von [Open-Meteo](https://open-meteo.com/).

> [!WARNING]
> **Update von 0.2.x** · Der Lastplan entfällt. Prüfe vor dem Update laufende Geräte und stelle sicher, dass sie rechtzeitig abschalten. Entferne die Schritte `update_load_plan` und `run_due_load_events` aus deinen Automationen. [Details zum Umstieg](reference.md#upgrading-from-02x)

<p align="center">
  <img src="../assets/card-de.png" width="430" alt="Beispiel einer Solarprognose mit 45 kWh Restenergie und einer Leistungsspitze um 12:45 Uhr">
  <br><sub>Beispiel · Heute kommen voraussichtlich noch 45 kWh vom Dach. Die gestrichelte Linie zeigt die vorsichtige Schätzung.</sub>
</p>

## 1. Installieren

[![Im Home Assistant Marketplace öffnen](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=wolpa29&repository=homeassistant-pv-forecast-planner&category=integration)

Wähle **Installieren** und verbinde bei Bedarf GitHub. Du kannst auch unter **Einstellungen → Marketplace** [diesen GitHub-Link](https://github.com/wolpa29/homeassistant-pv-forecast-planner) hinzufügen. Wähle als Typ **Integration**.

Starte Home Assistant neu. Falls sich die Einrichtung nicht öffnet, gehe zu **Einstellungen → Geräte & Dienste → Integration hinzufügen → PV Forecast Planner**.

## 2. Dein Dach einrichten

Ich würde mit **Beispielmodell anpassen** anfangen. Dafür brauchst du keine eigenen Messdaten.

| Schritt | Was trage ich ein? |
| --- | --- |
| Deine Photovoltaikanlage | Standort und Zeitzone prüfen. Für die Ausrichtung gilt 90° Ost, 180° Süd und 270° West. Ein flaches Modul hat 0° Neigung. |
| Modell einrichten | Spitzenleistung in Watt. Bei einer Anlage mit 8 kWp trägst du **8000** ein. |
| Prognose und Aktualisierung | Zum Einstieg **2 Tage**, Faktor **0,90** und Wetterabruf alle **3 Stunden**. Zwei Tage umfassen heute und morgen. |

Bei 4 kW erwarteter Leistung ergibt der Faktor 0,90 eine vorsichtige Schätzung von 3,6 kW. Der Ertrag kann auch niedriger ausfallen. Das Beispielmodell stammt von einer anderen Anlage. Vergleiche die ersten Tage mit deinen Messwerten.

Open-Meteo erhält für die Wetterabfrage deinen Standort. Bei [neueren Modellen](model.de.md) kommen Ausrichtung und Neigung hinzu.

## 3. Karte hinzufügen

Lade die Seite neu. Wähle **Dashboard bearbeiten → Karte hinzufügen → PV Forecast Planner**. Nimm **PV-Prognose** für die durchgezogene und **Vorsichtige PV-Prognose** für die gestrichelte Linie. Ziehe über die Kurve, um einzelne Viertelstunden anzusehen.

Im **Energie-Dashboard** kannst du bei deiner Solarproduktion den vorhandenen Ertragszähler behalten und **PV Forecast Planner** als Prognoseanbieter auswählen.

[Manuelle Installation](reference.md#manual-installation) · [Karten-YAML](reference.md#dashboards) · [Eigenes Modell](model.de.md) · [Batterieprognose](https://github.com/wolpa29/homeassistant-battery-forecast)
