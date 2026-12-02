CREATE TABLE asignaturas (
    id           INTEGER PRIMARY KEY,
    nombre       TEXT NOT NULL UNIQUE,
    color        TEXT NOT NULL,              -- token de paleta: 'pizarra', 'ocre'...
    idioma       TEXT NOT NULL DEFAULT 'es',
    vocabulario  TEXT NOT NULL DEFAULT ''    -- se pasa a Whisper como initial_prompt
);

CREATE TABLE grabaciones (
    id             INTEGER PRIMARY KEY,
    uuid           TEXT NOT NULL UNIQUE,     -- nombre del archivo en data/audio/
    ext            TEXT NOT NULL,
    asignatura_id  INTEGER NOT NULL REFERENCES asignaturas(id),
    titulo         TEXT,
    titulo_auto    INTEGER NOT NULL DEFAULT 0,
    fecha          TEXT NOT NULL,            -- 'AAAA-MM-DD'
    duracion_s     REAL,
    n_personas     INTEGER,
    estado         TEXT NOT NULL DEFAULT 'en_cola'
                   CHECK (estado IN ('en_cola','convirtiendo','transcribiendo',
                                     'separando_voces','resumiendo','listo','error')),
    error          TEXT,
    resumen_md     TEXT,
    nota_path      TEXT,                     -- relativa a data/
    creada_en      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE hablantes (
    id            INTEGER PRIMARY KEY,
    grabacion_id  INTEGER NOT NULL REFERENCES grabaciones(id) ON DELETE CASCADE,
    etiqueta      TEXT NOT NULL,             -- 'SPEAKER_00' o 'DESCONOCIDO'
    nombre        TEXT NOT NULL,
    rol           TEXT NOT NULL CHECK (rol IN ('profesor','alumno','otro')),
    color         TEXT NOT NULL,
    UNIQUE (grabacion_id, etiqueta)
);

CREATE TABLE segmentos (
    id            INTEGER PRIMARY KEY,
    grabacion_id  INTEGER NOT NULL REFERENCES grabaciones(id) ON DELETE CASCADE,
    hablante_id   INTEGER NOT NULL REFERENCES hablantes(id),
    inicio_s      REAL NOT NULL,
    fin_s         REAL NOT NULL,
    texto         TEXT NOT NULL
);

CREATE INDEX idx_segmentos_grabacion ON segmentos (grabacion_id, inicio_s);
CREATE INDEX idx_grabaciones_fecha   ON grabaciones (fecha DESC);
