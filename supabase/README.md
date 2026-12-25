# Supabase — esquema de PROGANA Fantasy

Proyecto Supabase: **progana-fantasy** (org Nexus_Eterno, ref `zqqylkabzlqhtfhmbxse`).

Este directorio versiona los cambios de esquema de la base de datos junto con la app
que depende de ellos. Hasta ahora los cambios se hacían solo en el dashboard; a partir
de aquí cada cambio de esquema (funciones/RPC, tablas, policies, enums) queda como un
archivo de migración aquí.

## Convención

- Un archivo por cambio en `migrations/`, nombrado `YYYYMMDDHHMMSS_descripcion.sql`
  (timestamp en UTC). Se aplican en orden por nombre.
- El SQL debe ser re-ejecutable cuando se pueda (`CREATE OR REPLACE`, `IF NOT EXISTS`,
  `DROP ... IF EXISTS`).
- Al recrear una función (cambio de firma), repón sus `GRANT`/`REVOKE` para no alterar
  la seguridad (Postgres reañade `EXECUTE` a `PUBLIC` al crear).

## Cómo aplicar

Dos caminos:

1. **Dashboard (lo que usamos hoy):** pegar el SQL del archivo en el editor SQL y correr.
   Deja igual el archivo como registro.
2. **CLI de Supabase (recomendado a futuro):**
   ```bash
   supabase init                     # genera config.toml (una sola vez)
   supabase link --project-ref zqqylkabzlqhtfhmbxse
   supabase db push                  # aplica las migraciones pendientes
   ```

> Nota: aún no está el scaffold completo del CLI (`config.toml`). Correr `supabase init`
> una vez lo genera y deja `db push` listo.

## Migraciones

- `20261225212856_crear_quiniela_liga_monto_elegible.sql` — el promotor (cuenta Pro)
  puede elegir el monto de la quiniela de liga (parámetro `p_monto`, libre, ≥ 0).
  Antes era fijo `capacidad × 3.50`.
