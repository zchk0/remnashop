-- Broadcasts to the ToBeVPN apps. Runs on every device-init and only adds labels,
-- so the previous image still starts on this database.
ALTER TYPE public.broadcastdelivery ADD VALUE IF NOT EXISTS 'APP';
ALTER TYPE public.broadcastchannel ADD VALUE IF NOT EXISTS 'APP';
