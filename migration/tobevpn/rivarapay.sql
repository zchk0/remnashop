-- Add the enum value without enabling the shop. New enum values can be used
-- only after the transaction installing this projection revision commits.
ALTER TYPE public.payment_gateway_type ADD VALUE IF NOT EXISTS 'RIVARAPAY';
