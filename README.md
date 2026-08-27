# POC PI Connectivity — Codex plugin

Conversión mínima del `.mcpb`: **solo conectividad**.

Arquitectura:

```text
Codex -> MCP stdio local -> Python stdlib -> HTTP POST /sql -> SurrealDB
```

No incluye prompts, HTML, resources ni skills. No requiere instalar paquetes Python.

## Requisito

- Python 3.10+ disponible como `python` en PATH.

## Instalar desde esta carpeta

```bash
codex plugin marketplace add /RUTA/A/poc-pi-codex-marketplace
codex plugin add poc-pi-connectivity@poc-pi-local
```

Después, iniciar una conversación nueva en Codex y probar:

```text
Usá query_surrealdb con: RETURN 1;
```

## Configuración de conexión

Editar `plugins/poc-pi-connectivity/.mcp.json` antes de instalar si querés cambiar:

- `SURREAL_URL`
- `SURREAL_NS`
- `SURREAL_DB`
- `SURREAL_USER`
- `SURREAL_PASS`

El bundle conserva los valores de conectividad del `.mcpb` original.
