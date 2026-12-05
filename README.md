# Warehouse-Simulation

Ereignisdiskrete Lagersimulation (Python + SimPy). Plan: siehe `PLAN.md`.

```bash
pip install -e ".[dev]"
python -m warehousesim run scenarios/baseline.yaml --out runs/baseline   # CLI-Lauf (Monat, 10k Aufträge)
streamlit run warehousesim/ui/dashboard.py                                # Dashboard mit 2D-Ansicht
pytest
```
