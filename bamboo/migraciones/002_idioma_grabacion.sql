-- Cada grabación guarda el idioma con el que se transcribe; asignaturas.idioma es solo el de por defecto.
ALTER TABLE grabaciones ADD COLUMN idioma TEXT NOT NULL DEFAULT 'es';
UPDATE grabaciones SET idioma = (SELECT idioma FROM asignaturas WHERE id = asignatura_id);
