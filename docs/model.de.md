# Das richtige PV-Modell wählen

Für den Einstieg lässt sich das mitgelieferte **Beispielmodell** ausdrücklich auswählen. Seine Bezugsleistung beträgt 8.960 W. Die eingestellte Anlagenleistung skaliert das Ergebnis proportional. Verschattung, Dachflächen, Wechselrichtergrenzen und Wetterfehler bleiben anlagenspezifisch. Der vorsichtige Wert ist die erwartete Leistung mal Sicherheitsfaktor. Auch mit diesem Abschlag kann die Erzeugung geringer ausfallen.

Für das eigene Dach empfiehlt sich ein Modell aus den [eigenen Viertelstundenwerten](../tools/README.md). Prüfe zuerst einige klare und bewölkte Tage einschließlich Sonnenaufgang und Sonnenuntergang. Vergleiche anschließend gespeicherte Vorhersagen mit späteren Messwerten, getrennt nach Vorlaufzeit. Nur so lässt sich abschätzen, wie groß die Abweichungen für das eigene Dach sind.

## Modell wechseln

1. Kopiere `model.json` und `features.json` aus demselben Training in einen eigenen Ordner unter `/config/pv_forecast_planner/models/`, beispielsweise `dach-2026/`. Ein neuer Ordner erhält den vorigen Stand für den Rückwechsel.
2. Wähle den Ordner in der Integration. Übernimm Standort, Zeitzone, Modulwinkel und zweites Wettermodell aus dem Training. Beim Azimut bedeuten 0° Norden, 90° Osten, 180° Süden und 270° Westen. 350° liegt nahe Norden.
3. Aktualisiere die Prognose und prüfe den Zeitraum. Ein Wechsel der Modell- oder Konfigurationskennung verwirft den bisherigen Cache. Bei Dateiaustausch im bestehenden Ordner erkennt der nächste Modellabruf Änderungen an beiden Dateien.

Die Laufzeit liest numerische XGBoost-Bäume mit einem Zielwert und `reg:squarederror`. Sie prüft Modell und Merkmale vor dem ersten Wetterabruf. Bei neuen Exporten erkennt eine Prüfsumme in den Metadaten auch vertauschte Modelldateien gleicher Größe. Ein lokales Python-Modul wertet Eingaben, Schwellen und Summen in Float32 aus. Home Assistant benötigt weder XGBoost noch die Trainingsumgebung.

## Merkmale und Zeitbezug

| Merkmal | Schema 1 einschließlich Beispiel | Schema 2 aus neuen Wetterdateien |
| --- | --- | --- |
| `feature_schema_version` in `features.json` | fehlt oder 1 | 2 |
| Modulwinkel | intern für das Sonnenmodell | intern und an [Open-Meteo](https://open-meteo.com/en/docs) mit umgerechnetem Azimut |
| Strahlung und Sonnenscheindauer | bisherige Zeitzuordnung | Messintervall bis 10:15 gehört zum Block ab 10:00 |
| Fehlende optionale Wetterwerte | 0 wie im bisherigen Modell | fehlend, XGBoost verwendet den trainierten Standardzweig |

Für Schema 2 müssen beide Wetterdateien neu geladen, der Datensatz neu erstellt und das Modell neu trainiert werden. Eine manuelle Änderung der Versionsnummer verändert die Bedeutung der Eingaben und verfälscht das Ergebnis.

## Zeitfenster und Ausfälle

- Ein Punkt beschreibt die mittlere Leistung in W ab seinem Zeitstempel bis zur nächsten Viertelstunde. Von 10:07 bis 10:15 ergeben 3.000 W noch 0,4 kWh. Die gesamte verbleibende Energie verwendet bei jedem neuen Stand nur die verbleibenden Sekunden.
- Die Dauer wird in UTC berechnet. „Heute“ und „Morgen“ folgen den Mitternachtsgrenzen der Anlagenzeitzone. Damit hat ein Tag in Wien bei Zeitumstellung 23 oder 25 Stunden. „Nächste 24 Stunden“ bleibt ein gleitendes Fenster mit genau 24 Stunden.
- Für jeden Block müssen beide Wettermodelle horizontale und geneigte Globalstrahlung liefern. Eine Lücke beendet die nutzbare Reihe. Fehlen die Pflichtdaten schon für den aktuellen Block, schlägt der Abruf fehl. Teilweise abgedeckte Zeitfenster haben keinen Energiewert. Die restliche Gesamtenergie bezieht sich auf den verfügbaren Zeitraum.
- Bei einer berechneten Sonnenhöhe von höchstens −5° am Blockbeginn beträgt die Leistung 0 W. Diese konservative Grenze lässt Raum für Dämmerung und gemischte Viertelstunden.
- Eine gespeicherte Reihe verfällt mit Ablauf des letzten Blocks oder nach 26 Stunden, je nachdem, was zuerst eintritt. Lücken, doppelte Zeiten, nicht endliche Leistungen oder ein vorsichtiger Wert über dem Erwartungswert machen die Reihe ungültig.
