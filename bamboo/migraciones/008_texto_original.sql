-- Para corregir frases sin perder lo que oyó Whisper.
ALTER TABLE segmentos ADD COLUMN texto_whisper TEXT;  -- el texto antes de la primera corrección; NULL si no se ha tocado
ALTER TABLE segmentos ADD COLUMN corregida TEXT;      -- 'gemini' o 'mano'; lo puesto a mano, Gemini no lo cambia
