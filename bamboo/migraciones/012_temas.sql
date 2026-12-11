-- Temas dentro de cada asignatura: una clase está en uno solo (o en ninguno). Al borrar un tema, sus clases se quedan sin tema.
-- 'descripcion' = el resumen del último PDF; 'prompt_tutor' = el último prompt de tutor (se vuelve a copiar sin otra petición).
-- vault_path / vault_hash: la nota del tema en el vault y la huella de lo último que escribió Bamboo, como en las clases.
CREATE TABLE temas (
    id             INTEGER PRIMARY KEY,
    asignatura_id  INTEGER NOT NULL REFERENCES asignaturas(id) ON DELETE CASCADE,
    nombre         TEXT NOT NULL COLLATE NOCASE,
    descripcion    TEXT NOT NULL DEFAULT '',
    pdf_path       TEXT,                    -- ruta absoluta del último PDF (en la carpeta de descargas)
    pdf_fecha      TEXT,
    prompt_tutor   TEXT,
    prompt_fecha   TEXT,
    vault_path     TEXT,
    vault_hash     TEXT,
    creado_en      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (asignatura_id, nombre)
);

ALTER TABLE grabaciones ADD COLUMN tema_id INTEGER REFERENCES temas(id) ON DELETE SET NULL;
CREATE INDEX idx_grabaciones_tema ON grabaciones (tema_id);
