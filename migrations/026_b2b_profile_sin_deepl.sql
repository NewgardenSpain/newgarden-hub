-- Revierte 025: con deepl_target B2B pasaba a ser destino de traducción y las campañas
-- sobrescribían sus textos propios. B2B solo debe usarse para crear productos que no existen.
UPDATE translation_profiles SET deepl_target=NULL,formality=NULL,updated_at=now()
WHERE store_code='B2B' AND shopify_locale='es';
