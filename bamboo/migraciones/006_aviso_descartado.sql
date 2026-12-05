-- "No es el profesor": esa voz ya no vuelve a salir en el aviso "¿Es también el profesor?".
ALTER TABLE hablantes ADD COLUMN aviso_descartado INTEGER NOT NULL DEFAULT 0;
