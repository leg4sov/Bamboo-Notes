-- Frases que pueden ser ruido (pyannote no oyó a nadie): no van al resumen ni a las notas.
ALTER TABLE segmentos ADD COLUMN dudosa INTEGER NOT NULL DEFAULT 0;
