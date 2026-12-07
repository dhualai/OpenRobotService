SELECT id,name,IFNULL(path,''),IFNULL(parent,0) FROM zt_module ORDER BY id;
