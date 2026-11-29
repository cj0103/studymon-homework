-- v25 道具系统：区域已抓清单 / 道具存量 / 道具流水 / 宝可梦属性增量
CREATE TABLE IF NOT EXISTS region_caught (
    id INT PRIMARY KEY AUTO_INCREMENT,
    student_id INT NOT NULL,
    region_id INT NOT NULL,
    pokedex_no INT NOT NULL,
    create_time DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (student_id, region_id, pokedex_no)
) COMMENT='图鉴清单制：该区该怪已抓→永久退出该区野生池';

CREATE TABLE IF NOT EXISTS item_inventory (
    id INT PRIMARY KEY AUTO_INCREMENT,
    student_id INT NOT NULL,
    item_key VARCHAR(30) NOT NULL,
    qty INT NOT NULL DEFAULT 0,
    update_time DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (student_id, item_key)
) COMMENT='道具存量：item_key=candy_lv_S/candy_atk_M/...（lv=等级糖,atk/def/spd/hp=属性糖）';

CREATE TABLE IF NOT EXISTS item_ledger (
    id INT PRIMARY KEY AUTO_INCREMENT,
    student_id INT NOT NULL,
    item_key VARCHAR(30) NOT NULL,
    delta INT NOT NULL,
    reason VARCHAR(30) NOT NULL,
    ref_id INT NOT NULL DEFAULT 0,
    create_time DATETIME DEFAULT CURRENT_TIMESTAMP
) COMMENT='道具收支流水：gain_catch=糖果田捕捉奖励 / use=使用';

CREATE TABLE IF NOT EXISTS pokemon_bonus (
    trainer_pokemon_id INT PRIMARY KEY,
    bonus_hp INT NOT NULL DEFAULT 0,
    bonus_atk INT NOT NULL DEFAULT 0,
    bonus_def INT NOT NULL DEFAULT 0,
    bonus_spd INT NOT NULL DEFAULT 0,
    update_time DATETIME DEFAULT CURRENT_TIMESTAMP
) COMMENT='属性糖果增量（实际属性点，stats_at 末尾叠加）';
