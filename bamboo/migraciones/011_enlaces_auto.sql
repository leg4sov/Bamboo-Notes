-- Las notas del vault de la asignatura de las que trata la clase (elegidas al hacer el resumen), para que su nota
-- se rehaga igual. JSON con las rutas relativas al vault; NULL = aún sin elegir (se eligen al exportar).
ALTER TABLE grabaciones ADD COLUMN enlaces_auto TEXT;
