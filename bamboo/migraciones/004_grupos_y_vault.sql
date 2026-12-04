-- Grupos de asignaturas (ASIR, UPC...): un solo nivel. 'enlaces' = notas del vault a las que enlazan sus clases.
CREATE TABLE grupos (
    id       INTEGER PRIMARY KEY,
    nombre   TEXT NOT NULL UNIQUE,
    enlaces  TEXT NOT NULL DEFAULT ''          -- una nota por línea, p. ej. 'ASIR'
);

ALTER TABLE asignaturas ADD COLUMN grupo_id INTEGER REFERENCES grupos(id) ON DELETE SET NULL;
ALTER TABLE asignaturas ADD COLUMN carpeta_vault TEXT NOT NULL DEFAULT '';   -- relativa al vault; '' = no se exporta
ALTER TABLE asignaturas ADD COLUMN enlaces TEXT NOT NULL DEFAULT '';

-- Nota exportada: ruta relativa al vault y huella de lo último que escribió Bamboo (si no coincide, la editó Oleg).
ALTER TABLE grabaciones ADD COLUMN vault_path TEXT;
ALTER TABLE grabaciones ADD COLUMN vault_hash TEXT;

-- Las asignaturas pasan a la paleta verde (las voces conservan la suya).
UPDATE asignaturas SET color = CASE color
    WHEN 'pizarra' THEN 'bambu' WHEN 'ocre' THEN 'musgo' WHEN 'terracota' THEN 'pino'
    WHEN 'ciruela' THEN 'salvia' WHEN 'turquesa' THEN 'jade' ELSE 'oliva' END;
