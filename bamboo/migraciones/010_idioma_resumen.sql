-- El resumen puede escribirse en español o en inglés (Ajustes). Cada clase recuerda el idioma del suyo, para que su
-- nota y su cabecera sigan igual aunque luego cambie el ajuste: solo cambian los resúmenes nuevos o regenerados.
ALTER TABLE grabaciones ADD COLUMN resumen_idioma TEXT NOT NULL DEFAULT 'es';
