-- B2B: la creación de productos solo considera destinos con perfil que tenga deepl_target.
-- Su idioma es es (igual que el origen), así que build_product_creation copia sin traducir.
UPDATE translation_profiles SET deepl_target='ES',formality='prefer_less',updated_at=now()
WHERE store_code='B2B' AND shopify_locale='es' AND deepl_target IS NULL;
