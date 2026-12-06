# Warehouse-Simulation

Ereignisdiskrete Lagersimulation (Python + SimPy). Plan und Status: `PLAN.md`.

```bash
pip install -e ".[dev]"
streamlit run warehousesim/ui/dashboard.py                                # Dashboard (2D-Ansicht, KPIs, Vergleich, Inspektion)
python -m warehousesim run scenarios/baseline.yaml --out runs/baseline   # CLI-Lauf (Monat, 10k Aufträge)
python -m warehousesim sweep experiments/putaway_turnover.yaml           # Strategievergleich mit Konfidenzintervallen
python -m warehousesim real examples/fake_real --calibrate               # Realdaten importieren/validieren
pytest
```

## Parameter ändern

Es gibt zwei Ebenen:

1. **Standardwerte in Dateien** – `scenarios/*.yaml`. `baseline.yaml` enthält *alle* Parameter mit Standardwert und
   Kommentaren (`python -m warehousesim dump` gibt dieselbe Liste aus). Eigene Varianten als neue Datei, die nur
   Änderungen enthält:
   ```yaml
   extends: baseline.yaml
   name: viel_uebergroesse
   workload: {oversize_share: 0.08}
   layout: {oversize_nodes: 12}
   ```
   Tippfehler in Schlüsseln werden als Fehler gemeldet. Das Dashboard lädt die gewählte Datei beim Start.
2. **Im Dashboard** – Regler in der Seitenleiste starten mit den Werten der Datei. Unter **„Erweitert (YAML)“**
   kannst du jeden beliebigen Parameter überschreiben (nur die geänderten Schlüssel eintragen), die vollständige
   aktuelle Konfiguration ansehen, herunterladen oder per **„Speichern“** als neue Szenario-Datei ablegen.

Reihenfolge: Datei → Regler → Erweitert-Überschreibungen.
