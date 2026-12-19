-- OFFLINE migration template. Review table lock/online-DDL behavior before execution.
ALTER TABLE ac_entity_user_list
    ADD COLUMN business_ext VARCHAR(2048) NULL COMMENT 'Business extension JSON map, e.g. {"capacity": 32}';
