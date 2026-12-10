SELECT id,title,module,stage,status,category,type,openedDate,IFNULL(releasedDate,''),IFNULL(closedDate,'') FROM zt_story WHERE product=1 ORDER BY id;
