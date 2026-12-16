# Actualización automática de props_jugadores.json

GitHub Actions corre `actualizar_props.py` todos los días a las 11:00 UTC (5:00 en la CDMX).
El script descarga de nflverse y genera `props_jugadores.json`. Solo hace commit si cambiaron
los datos; si solo cambió la hora de `generado`, no escribe nada.

## Qué va en el repo `props` (respetando las rutas)

```
props/
├── index.html                          (ya está)
├── props_jugadores.json                (ya está; el robot lo actualiza)
├── actualizar_props.py                 nuevo
├── requirements.txt                    nuevo
└── .github/workflows/actualizar_props.yml   nuevo
```

## Subirlo desde la web de GitHub

1. Abre el repo `props` → **Add file → Upload files**. Arrastra `actualizar_props.py` y
   `requirements.txt` → **Commit changes**.
2. El workflow: **Add file → Create new file**. En el nombre escribe completo
   `.github/workflows/actualizar_props.yml` (al escribir cada `/` GitHub crea la carpeta).
   Pega el contenido del archivo → **Commit changes**.
   (Así se evita el problema de arrastrar carpetas que empiezan con punto.)
3. **Settings → Actions → General → Workflow permissions**: elige **Read and write permissions** → Save.
   (El archivo ya pide `contents: write`, pero si el repo lo tiene bloqueado aquí, el push falla.)

## Probarlo desde la pestaña Actions

1. **Actions** → a la izquierda **Actualizar props** → **Run workflow** → **Run workflow**.
2. Espera a que salga la palomita verde (1–3 minutos). Abre la corrida y el paso
   **Generar props_jugadores.json**: dice `actualizado` o `sin cambios` y la semana actual.
3. Si dijo `actualizado`, en **Code** verás un commit de `github-actions[bot]`. Unos minutos
   después GitHub Pages publica el JSON nuevo (recarga la calculadora con Ctrl+F5).

## Si algo falla

- **Falla "Instalar Python"**: cambia `python-version: "3.15"` por `"3.14"` en el `.yml`.
- **Falla el push (403)**: revisa el paso 3 de arriba.
- **Falla la descarga**: nflverse no respondió; el JSON publicado se queda como estaba. Vuelve a
  correrlo a mano más tarde.
- GitHub apaga los workflows programados si el repo pasa 60 días sin actividad (por ejemplo,
  en el receso de temporada). Se vuelven a prender en **Actions → Enable workflow**.

## Mantenimiento

El script es una copia independiente de `exportar_props.py`. Si cambias la regla de titulares o
el formato en el proyecto, cambia también `actualizar_props.py` (la prueba
`tests/test_actualizar_props.py` del proyecto avisa si ya no coinciden) y vuelve a subirlo.
