-- Gemini también arregla frases que la separación de voces dejó en el hablante equivocado, sin perder el original.
ALTER TABLE segmentos ADD COLUMN hablante_whisper INTEGER;               -- la voz antes del primer cambio; NULL si no se ha tocado
ALTER TABLE segmentos ADD COLUMN voz_a_mano INTEGER NOT NULL DEFAULT 0;  -- 1 = decidido por ti: Gemini ya no la cambia
ALTER TABLE segmentos ADD COLUMN movida_con INTEGER;                     -- frase con la que se intercambiaron palabras
