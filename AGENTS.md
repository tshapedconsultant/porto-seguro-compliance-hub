# Instrucciones para agentes — Porto Seguro Compliance Hub

Este archivo es la fuente de instrucciones. `.cursor/rules/00-project-guardrails.mdc` solo remite aquí.

## Propósito y arquitectura

Arquitectura de referencia de Responsible AI para una evaluación técnica. No es una decisión de conformidad del EU AI Act, ni una EIPD firmada, ni un libro de pólizas real.

Cinco capas, un rastro de auditoría de demostración:

1. Datos: dataset público de Kaggle Porto Seguro (`train.csv`, filas anonimizadas `ps_*`). No son asegurados identificables.
2. Modelo: clasificador EBM (InterpretML) con umbral sobre hold-out. El entrenamiento no forma parte del job de gobernanza de CI.
3. Gobernanza: sesgo, robustez y enrutado de supervisión humana.
4. Monitorización: deriva KS y SLO en `src/monitoring/`.
5. Plano de control: `src/control_plane/runtime.py` (`execute_guarded`) envuelve la inferencia de `api_server.py`.

`streamlit run app.py` arranca el hub. `python api_server.py` sirve la API en el puerto 8000. La inferencia sana necesita artefactos locales; el dashboard de la model card puede abrirse sin `train.csv` ni `.pkl`.

Los JSON de la raíz (`eu_ai_act_conformity_v1.json`, `gdpr_dpia_v1.json`) son evidencia técnica de la demo. No son un expediente Art. 43 ni una consulta previa Art. 36.

## Estructura y entradas

| Ruta | Rol |
| --- | --- |
| `app.py` | Hub Streamlit. |
| `api_server.py` | API de inferencia. |
| `src/control_plane/` | Plano de control y biblioteca regulatoria. |
| `src/models/`, `src/data_processing/`, `src/monitoring/` | Entrenamiento, features y deriva. |
| `run_training.py` | Entrenamiento. No lo lanza CI en cada push. |
| `tests/test_control_plane*.py`, `tests/test_api_security.py`, `tests/test_dpia_workspace.py` | Suite de gobernanza, siempre en CI. |
| `tests/test_ebm_pipeline.py` y vecinos | Suite ML, solo si cambian rutas de modelo o en el cron semanal. |
| `.github/workflows/ci.yml` | Gobernanza en cada push/PR a `master`. ML condicionado. Cron domingo 06:00 UTC. |

## Comandos

Gobernanza, igual que el job `tests` de CI:

```bash
pip install -r requirements_streamlit.txt -r requirements_api.txt
pip install pytest pandas numpy
python -m pytest tests/test_dpia_workspace.py tests/test_control_plane.py tests/test_control_plane_security.py tests/test_api_security.py tests/test_import_surface.py tests/test_gdpr_evidence.py tests/test_monitoring_slos.py -q
```

Suite ML sintética, solo cuando el cambio toca modelo, features o deriva:

```bash
pip install -r requirements-ml.lock
python -m pytest tests/test_feature_engineering.py tests/test_proper_pipeline.py tests/test_ebm_pipeline.py tests/test_drift_monitoring.py tests/test_model_evaluation.py tests/test_robustness.py tests/test_fairness_subgroups.py tests/test_synthetic_robustness.py -q --tb=short
```

No hay linter configurado en CI. No añadas uno que falle en silencio.

## Reglas de diseño

- Inspecciona el módulo y sus tests antes de editar.
- El enrutado de supervisión y la autorización de la inferencia viven en el plano de control, no en un LLM.
- No cambies métricas de hold-out, umbrales publicados ni JSON de evidencia para que un texto quede más redondo. Esos números salen de una ejecución de entrenamiento.
- No presentes `ROADMAP_V2.md` como trabajo hecho.
- No borres tests ni marques el job ML como éxito si pytest falla.
- `workflow_dispatch` con `suite=default` no dispara la suite ML. `suite=release` y el cron sí.

## Seguridad, privacidad y secretos

- No hay API keys de un proveedor LLM en el flujo de gobernanza.
- No subas `.env`, claves privadas ni datos de personas reales. `train.csv` es el dataset público de Kaggle.
- No registres payloads de predicción con identificadores que el código no registre ya.
- No ejecutes código generado por un modelo. Este repo entrena y puntúa un EBM; no es un agente con herramientas.

## Validación antes de aceptar código generado

1. La suite de gobernanza de arriba pasa.
2. Si el diff toca `src/models/`, `src/data_processing/`, `src/monitoring/` o los tests ML, corre la suite sintética.
3. El README no gana afirmaciones que el código no cumple (certificación, presentación ante la AEPD, producción de una aseguradora).
4. Un defecto corregido lleva un test de regresión.

## Límites

- Demo y arquitectura de referencia. La rama por defecto es `master`.
- CI de gobernanza usa Python 3.12, no una matriz 3.11/3.12.
- Los artefactos de modelo en `models/artifacts/` están fuera de git.
