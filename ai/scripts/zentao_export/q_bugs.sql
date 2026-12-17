SELECT id,title,module,severity,status,resolution,openedDate,IFNULL(resolvedDate,''),IFNULL(resolvedBuild,'') FROM zt_bug WHERE product=1 ORDER BY id;
