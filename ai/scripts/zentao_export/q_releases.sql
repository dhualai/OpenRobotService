SELECT id,name,date,IFNULL(stories,''),IFNULL(bugs,''),IFNULL(leftBugs,''),deleted FROM zt_release WHERE product=1 ORDER BY date,id;
