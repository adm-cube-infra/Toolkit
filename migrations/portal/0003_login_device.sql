ALTER TABLE public.origins ADD COLUMN IF NOT EXISTS login_app text,
                    ADD COLUMN IF NOT EXISTS os_version text,
                    ADD COLUMN IF NOT EXISTS browser_version text;
