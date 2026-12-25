-- Migración: el creador elige el monto en crear_quiniela_liga
--
-- Aplicada en producción el 2026-12-25 vía el editor SQL del dashboard (Supabase).
-- Este archivo deja el cambio versionado en el repo.
--
-- Antes: monto_cobrado se calculaba solo como capacidad * 3.50 (10 participantes = $35),
--        sin que el creador pudiera decidirlo.
-- Ahora: nuevo parámetro p_monto (numeric, DEFAULT NULL). El creador pone cualquier
--        monto >= 0 (totalmente libre, sin mínimo). Si no se manda p_monto, se usa la
--        fórmula anterior (capacidad * 3.50), así los clientes actuales no se rompen.
--
-- Cambia la firma, por eso se recrea (DROP + CREATE). Se repara el EXECUTE a PUBLIC
-- que Postgres reañade al crear, para conservar la seguridad original (solo authenticated).

DROP FUNCTION IF EXISTS public.crear_quiniela_liga(text, text, integer, integer[]);

CREATE OR REPLACE FUNCTION public.crear_quiniela_liga(
  p_nombre        text,
  p_descripcion   text,
  p_capacidad     integer,
  p_partido_ids   integer[],
  p_monto         numeric DEFAULT NULL          -- NUEVO: monto que elige el creador
)
RETURNS quinielas_liga
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'public'
AS $function$
DECLARE
  v_quiniela quinielas_liga;
  v_slug   text;
  v_primer timestamptz;
  v_ultimo timestamptz;
  v_uid    uuid := auth.uid();
  v_n      int  := COALESCE(array_length(p_partido_ids, 1), 0);
  i        int;
BEGIN
  IF v_uid IS NULL THEN RAISE EXCEPTION 'No autenticado'; END IF;
  IF NOT es_pro() THEN RAISE EXCEPTION 'Solo cuentas Pro pueden crear quinielas'; END IF;
  IF v_n < 8 OR v_n > 14 THEN
    RAISE EXCEPTION 'La quiniela debe tener entre 8 y 14 partidos (recibidos: %)', v_n;
  END IF;
  IF p_monto IS NOT NULL AND p_monto < 0 THEN          -- NUEVO: validación
    RAISE EXCEPTION 'El monto no puede ser negativo (recibido: %)', p_monto;
  END IF;
  IF ( SELECT count(*) FROM partidos_liga
       WHERE id = ANY(p_partido_ids) AND estado = 'programado' ) <> v_n THEN
    RAISE EXCEPTION 'Algunos partidos no existen o ya no estan disponibles';
  END IF;

  SELECT min(fecha_hora), max(fecha_hora) INTO v_primer, v_ultimo
    FROM partidos_liga WHERE id = ANY(p_partido_ids);

  v_slug := lower(regexp_replace(p_nombre, '[^a-zA-Z0-9]+', '-', 'g'))
            || '-' || to_char(now(), 'YYYYMMDDHH24MISS');

  INSERT INTO quinielas_liga(
    nombre, slug, descripcion, promotor_id, tipo_quiniela,
    capacidad_maxima, num_participantes_est, monto_cobrado,
    apertura_inscripcion, cierre_inscripcion,
    fecha_primer_partido, fecha_ultimo_partido, estado
  )
  VALUES (
    p_nombre, v_slug, NULLIF(p_descripcion, ''), v_uid, 'privada_promotor',
    p_capacidad, p_capacidad,
    COALESCE(p_monto, p_capacidad * 3.50),             -- CAMBIO: usa el monto elegido
    now(), v_primer, v_primer, v_ultimo, 'borrador'
  )
  RETURNING * INTO v_quiniela;

  FOR i IN 1 .. v_n LOOP
    INSERT INTO partidos_liga_quiniela(quiniela_id, partido_liga_id, orden)
    VALUES (v_quiniela.id, p_partido_ids[i], i);
  END LOOP;

  RETURN v_quiniela;
END;
$function$;

REVOKE EXECUTE ON FUNCTION
  public.crear_quiniela_liga(text, text, integer, integer[], numeric) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
  public.crear_quiniela_liga(text, text, integer, integer[], numeric) TO authenticated;

NOTIFY pgrst, 'reload schema';
