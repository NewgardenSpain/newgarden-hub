-- B2B: su único idioma configurado (es, principal en Shopify) no tenía perfil de traducción,
-- así que /api/stores/B2B/shop-locales lo filtraba y la tienda no cargaba ningún locale.
INSERT INTO translation_profiles(store_code,shopify_locale,role,deepl_target,formality,require_review,active,notes)
VALUES ('B2B','es','base',NULL,NULL,false,true,'B2B: idioma principal es; contenido en español, sin destino DeepL')
ON CONFLICT DO NOTHING;
