SELECT id,name,date,IFNULL(stories,''),IFNULL(bugs,''),deleted FROM zt_build WHERE product=1 ORDER BY date,id;
