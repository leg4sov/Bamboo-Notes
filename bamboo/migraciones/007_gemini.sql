-- Ajustes generales que se cambian desde la web (las claves de Gemini viven aquí; data/ nunca va a git).
CREATE TABLE ajustes (
    clave TEXT PRIMARY KEY,
    valor TEXT NOT NULL
);
ALTER TABLE grabaciones ADD COLUMN resumen_origen TEXT;  -- 'gemini:<modelo>' u 'ollama:<modelo>'
ALTER TABLE grabaciones ADD COLUMN resumen_aviso TEXT;   -- por qué se hizo en local habiendo pedido Google
