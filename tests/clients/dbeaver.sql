-- DBeaver's connect and its navigator's lists: the statements DBeaver 26.3.2 (commit 1627234 of github.com/dbeaver/dbeaver, plugin
-- org.jkiss.dbeaver.ext.postgresql, Apache License 2.0) sends to a PostgreSQL 16 server when it connects with its default settings (1.1 to 1.13), with
-- "show all databases" and "show database statistics" (1.14, 1.15), on a database's properties (2.1), when its navigator opens a schema (4.1, 4.2)
-- and when it opens a table, its columns, constraints, indexes, references and DDL (5.1 to 5.10, 10.1, 10.3 to 10.5) and a sequence (7.2), quoted from its
-- source as pgJDBC sends them (each `?` written `$n`; 10.4's oid, which DBeaver writes in its text, a table's of the survey's); 1.8 is pgJDBC 42.7.15's
-- own text (BSD-2-Clause), which DBeaver asks for through it. R1 to R7 are the statements DBeaver 26.3.0 sent when it was run against the server and
-- the server refused (6fe), each as the run's log recorded it from pgJDBC; 9.1, 9.2 (a table's properties) and R8 those it refused after (6ff). Read by
-- tests/engine_dbeaver.py (docs/m3-engine.md 6fa to 6ff). Each
-- statement: its id, its source, the type pgJDBC declares for each parameter
-- (1043 `varchar`: `setString`; 20 `int8`: `setLong`), and its text up to a line that is `;` alone.

-- statement 1.1  PostgreDataSource.java:688 (pgJDBC setClientInfo)
-- params: none
SET application_name = 'DBeaver 26.3.2 - Main <main>'
;
-- statement 1.2  JDBCExecutionContext.java:309 (pgJDBC getTransactionIsolation)
-- params: none
SHOW TRANSACTION ISOLATION LEVEL
;
-- statement 1.3  PostgreServerExtension.java:121 / PostgreExecutionContext.java:177
-- params: none
SELECT reset_val FROM pg_settings WHERE name = 'search_path'
;
-- statement 1.4  PostgreExecutionContext.java:187
-- params: none
SELECT current_schema(),session_user
;
-- statement 1.5  PostgreDatabase.java:1460 SchemaCache
-- params: none
SELECT n.oid,n.*,d.description FROM pg_catalog.pg_namespace n
LEFT OUTER JOIN pg_catalog.pg_description d ON d.objoid=n.oid AND d.objsubid=0 AND d.classoid='pg_namespace'::regclass
 ORDER BY nspname
;
-- statement 1.6  PostgreDatabase.java:191 readDatabaseInfo
-- params: 1043
SELECT db.oid,db.* FROM pg_catalog.pg_database db WHERE datname=$1
;
-- statement 1.7  PostgreDataSource.java:183/943 SettingCache
-- params: 1043
select * from pg_catalog.pg_settings where name=$1
;
-- statement 1.8  JDBCSQLDialect.java:412 (pgJDBC getSQLKeywords)
-- params: none
select string_agg(word, ',') from pg_catalog.pg_get_keywords() where word <> ALL ('{a,abs,absolute,action,ada,add,admin,after,all,allocate,alter,always,and,any,are,array,as,asc,asensitive,assertion,assignment,asymmetric,at,atomic,attribute,attributes,authorization,avg,before,begin,bernoulli,between,bigint,binary,blob,boolean,both,breadth,by,c,call,called,cardinality,cascade,cascaded,case,cast,catalog,catalog_name,ceil,ceiling,chain,char,char_length,character,character_length,character_set_catalog,character_set_name,character_set_schema,characteristics,characters,check,checked,class_origin,clob,close,coalesce,cobol,code_units,collate,collation,collation_catalog,collation_name,collation_schema,collect,column,column_name,command_function,command_function_code,commit,committed,condition,condition_number,connect,connection_name,constraint,constraint_catalog,constraint_name,constraint_schema,constraints,constructors,contains,continue,convert,corr,corresponding,count,covar_pop,covar_samp,create,cross,cube,cume_dist,current,current_collation,current_date,current_default_transform_group,current_path,current_role,current_time,current_timestamp,current_transform_group_for_type,current_user,cursor,cursor_name,cycle,data,date,datetime_interval_code,datetime_interval_precision,day,deallocate,dec,decimal,declare,default,defaults,deferrable,deferred,defined,definer,degree,delete,dense_rank,depth,deref,derived,desc,describe,descriptor,deterministic,diagnostics,disconnect,dispatch,distinct,domain,double,drop,dynamic,dynamic_function,dynamic_function_code,each,element,else,end,end-exec,equals,escape,every,except,exception,exclude,excluding,exec,execute,exists,exp,external,extract,false,fetch,filter,final,first,float,floor,following,for,foreign,fortran,found,free,from,full,function,fusion,g,general,get,global,go,goto,grant,granted,group,grouping,having,hierarchy,hold,hour,identity,immediate,implementation,in,including,increment,indicator,initially,inner,inout,input,insensitive,insert,instance,instantiable,int,integer,intersect,intersection,interval,into,invoker,is,isolation,join,k,key,key_member,key_type,language,large,last,lateral,leading,left,length,level,like,ln,local,localtime,localtimestamp,locator,lower,m,map,match,matched,max,maxvalue,member,merge,message_length,message_octet_length,message_text,method,min,minute,minvalue,mod,modifies,module,month,more,multiset,mumps,name,names,national,natural,nchar,nclob,nesting,new,next,no,none,normalize,normalized,not,"null",nullable,nullif,nulls,number,numeric,object,octet_length,octets,of,old,on,only,open,option,options,or,order,ordering,ordinality,others,out,outer,output,over,overlaps,overlay,overriding,pad,parameter,parameter_mode,parameter_name,parameter_ordinal_position,parameter_specific_catalog,parameter_specific_name,parameter_specific_schema,partial,partition,pascal,path,percent_rank,percentile_cont,percentile_disc,placing,pli,position,power,preceding,precision,prepare,preserve,primary,prior,privileges,procedure,public,range,rank,read,reads,real,recursive,ref,references,referencing,regr_avgx,regr_avgy,regr_count,regr_intercept,regr_r2,regr_slope,regr_sxx,regr_sxy,regr_syy,relative,release,repeatable,restart,result,return,returned_cardinality,returned_length,returned_octet_length,returned_sqlstate,returns,revoke,right,role,rollback,rollup,routine,routine_catalog,routine_name,routine_schema,row,row_count,row_number,rows,savepoint,scale,schema,schema_name,scope_catalog,scope_name,scope_schema,scroll,search,second,section,security,select,self,sensitive,sequence,serializable,server_name,session,session_user,set,sets,similar,simple,size,smallint,some,source,space,specific,specific_name,specifictype,sql,sqlexception,sqlstate,sqlwarning,sqrt,start,state,statement,static,stddev_pop,stddev_samp,structure,style,subclass_origin,submultiset,substring,sum,symmetric,system,system_user,table,table_name,tablesample,temporary,then,ties,time,timestamp,timezone_hour,timezone_minute,to,top_level_count,trailing,transaction,transaction_active,transactions_committed,transactions_rolled_back,transform,transforms,translate,translation,treat,trigger,trigger_catalog,trigger_name,trigger_schema,trim,true,type,uescape,unbounded,uncommitted,under,union,unique,unknown,unnamed,unnest,update,upper,usage,user,user_defined_type_catalog,user_defined_type_code,user_defined_type_name,user_defined_type_schema,using,value,values,var_pop,var_samp,varchar,varying,view,when,whenever,where,width_bucket,window,with,within,without,work,write,year,zone}'::text[])
;
-- statement 1.9  PostgreDataSource.java:520
-- params: none
SELECT version()
;
-- statement 1.10  PostgreDataSource.java:527 isMetaObjectExists
-- params: none
SELECT * FROM pg_catalog.pg_enum WHERE 1<>1 LIMIT 1
;
-- statement 1.11  PostgreDataSource.java:534 isMetaObjectExists
-- params: none
SELECT reltype FROM pg_catalog.pg_class WHERE 1<>1 LIMIT 1
;
-- statement 1.12  PostgreDatabase.java:751 cacheDataTypes
-- params: none
SELECT t.oid,t.*,c.relkind,format_type(nullif(t.typbasetype, 0), t.typtypmod) as base_type_name, d.description
FROM pg_catalog.pg_type t
LEFT OUTER JOIN pg_catalog.pg_type et ON et.oid=t.typelem 
LEFT OUTER JOIN pg_catalog.pg_class c ON c.oid=t.typrelid
LEFT OUTER JOIN pg_catalog.pg_description d ON t.oid=d.objoid
WHERE t.typname IS NOT NULL
AND (c.relkind IS NULL OR c.relkind = 'c') AND (et.typcategory IS NULL OR et.typcategory <> 'C')
;
-- statement 1.13  PostgreDatabase.java:1570 EnumValueCache
-- params: none
SELECT * FROM pg_catalog.pg_enum
;
-- statement 1.14  PostgreDataSource.java:233 prepareReadDatabaseListStatement ("show all databases")
-- params: 1043
SELECT db.oid,db.* FROM pg_catalog.pg_database db WHERE 1 = 1 AND datallowconn AND NOT datistemplate OR db.datname =$1
ORDER BY db.datname
;
-- statement 1.15  PostgreDataSource.java:906 collectObjectStatistics ("show database statistics")
-- params: 20
SELECT db.datname,pg_database_size(db.oid) FROM pg_catalog.pg_database db WHERE db.oid=$1
;
-- statement 2.1  PostgreDatabase.java:329 getDescription
-- params: 1043
select description from pg_shdescription join pg_database on objoid = pg_database.oid where datname = $1
;
-- statement 4.1  PostgreSchema.java:957 TableCache prepareLookupStatement
-- params: 20
SELECT c.oid,c.*,d.description,pg_catalog.pg_get_expr(c.relpartbound, c.oid) as partition_expr,  pg_catalog.pg_get_partkeydef(c.oid) as partition_key 
FROM pg_catalog.pg_class c
LEFT OUTER JOIN pg_catalog.pg_description d ON d.objoid=c.oid AND d.objsubid=0 AND d.classoid='pg_class'::regclass
WHERE c.relnamespace=$1 AND c.relkind not in ('i','I','c')
;
-- statement 4.2  PostgreSchema.java:671 collectObjectStatistics
-- params: 20
select c.oid,CASE WHEN c.relkind = 'p' THEN (WITH RECURSIVE part_tree AS (SELECT c.oid AS relid UNION ALL SELECT i.inhrelid FROM pg_catalog.pg_inherits i JOIN part_tree pt ON i.inhparent = pt.relid) SELECT COALESCE(SUM(pg_catalog.pg_total_relation_size(part_tree.relid)), 0) FROM part_tree) ELSE pg_catalog.pg_total_relation_size(c.oid) END as total_rel_size,pg_catalog.pg_relation_size(c.oid) as rel_size FROM pg_class c WHERE c.relnamespace=$1
;
-- statement 5.1  PostgreSchema.java:1001 TableCache readChildren (a relation's columns)
-- params: 20
SELECT c.relname,a.*,pg_catalog.pg_get_expr(ad.adbin, ad.adrelid, true) as def_value,dsc.description,dep.objid
FROM pg_catalog.pg_attribute a
INNER JOIN pg_catalog.pg_class c ON (a.attrelid=c.oid)
LEFT OUTER JOIN pg_catalog.pg_attrdef ad ON (a.attrelid=ad.adrelid AND a.attnum = ad.adnum)
LEFT OUTER JOIN pg_catalog.pg_description dsc ON (c.oid=dsc.objoid AND a.attnum = dsc.objsubid)
LEFT OUTER JOIN pg_depend dep on dep.refobjid = a.attrelid AND dep.deptype = 'i' and dep.refobjsubid = a.attnum and dep.classid = dep.refclassid
WHERE NOT a.attisdropped AND c.relkind not in ('i','I','c') AND c.oid=$1
ORDER BY a.attnum
;
-- statement 5.2  PostgreSchema.java:1067 ConstraintCache (a table's constraints)
-- params: 20
SELECT c.oid,c.*,t.relname as tabrelname,rt.relnamespace as refnamespace,d.description, case when c.contype='c' then "substring"(pg_get_constraintdef(c.oid), 7) else null end consrc_copy
FROM pg_catalog.pg_constraint c
INNER JOIN pg_catalog.pg_class t ON t.oid=c.conrelid
LEFT OUTER JOIN pg_catalog.pg_class rt ON rt.oid=c.confrelid
LEFT OUTER JOIN pg_catalog.pg_description d ON d.objoid=c.oid AND d.objsubid=0 AND d.classoid='pg_constraint'::regclass
WHERE c.conrelid=$1
ORDER BY c.oid
;
-- statement 5.4  PostgreTable.java:393 initSuperTables
-- params: 20
SELECT i.*,c.relnamespace FROM pg_catalog.pg_inherits i,pg_catalog.pg_class c WHERE i.inhrelid=$1 AND c.oid=i.inhparent ORDER BY i.inhseqno
;
-- statement 5.5  PostgreSchema.java:1256 IndexCache (a table's indexes)
-- params: 20
SELECT i.*,i.indkey as keys,c.relname,c.relnamespace,c.relam,c.reltablespace,tc.relname as tabrelname,dsc.description,pg_catalog.pg_get_expr(i.indpred, i.indrelid) as pred_expr,pg_catalog.pg_get_expr(i.indexprs, i.indrelid, true) as expr,pg_catalog.pg_relation_size(i.indexrelid) as index_rel_size,pg_catalog.pg_stat_get_numscans(i.indexrelid) as index_num_scans FROM pg_catalog.pg_index i
INNER JOIN pg_catalog.pg_class c ON c.oid=i.indexrelid
INNER JOIN pg_catalog.pg_class tc ON tc.oid=i.indrelid
LEFT OUTER JOIN pg_catalog.pg_description dsc ON i.indexrelid=dsc.objoid
WHERE  i.indrelid=$1 ORDER BY tabrelname, c.relname
;
-- statement 5.6  PostgreDatabase.java:1170 AccessMethodCache
-- params: none
SELECT am.oid,am.* FROM pg_catalog.pg_am am 
ORDER BY am.oid
;
-- statement 5.7  PostgreTable.java:465 getSubInheritance
-- params: 20
SELECT i.*,c.relnamespace,c.relname,c.relispartition FROM pg_catalog.pg_inherits i,pg_catalog.pg_class c WHERE i.inhparent=$1 AND c.oid=i.inhrelid
;
-- statement 5.8  PostgreTable.java:282 getReferences
-- params: 20
SELECT DISTINCT connamespace FROM pg_catalog.pg_constraint WHERE confrelid=$1
;
-- statement 5.9  PostgreSchema.java:1067 ConstraintCache (a schema's constraints)
-- params: 20
SELECT c.oid,c.*,t.relname as tabrelname,rt.relnamespace as refnamespace,d.description, case when c.contype='c' then "substring"(pg_get_constraintdef(c.oid), 7) else null end consrc_copy
FROM pg_catalog.pg_constraint c
INNER JOIN pg_catalog.pg_class t ON t.oid=c.conrelid
LEFT OUTER JOIN pg_catalog.pg_class rt ON rt.oid=c.confrelid
LEFT OUTER JOIN pg_catalog.pg_description d ON d.objoid=c.oid AND d.objsubid=0 AND d.classoid='pg_constraint'::regclass
WHERE t.relnamespace=$1
ORDER BY c.oid
;
-- statement 5.10  PostgreTableReal.java:276 TriggerCache
-- params: 20
SELECT x.oid,x.*,p.pronamespace as func_schema_id,d.description
FROM pg_catalog.pg_trigger x
LEFT OUTER JOIN pg_catalog.pg_proc p ON p.oid=x.tgfoid 
LEFT OUTER JOIN pg_catalog.pg_description d ON d.objoid=x.oid AND d.objsubid=0 
WHERE x.tgrelid = $1 AND NOT x.tgisinternal
;
-- statement 7.2  PostgreSequence.java:172 loadAdditionalInfo (a sequence's properties; an identity column's, for the table's DDL)
-- params: 1043,1043
SELECT * from pg_catalog.pg_sequences WHERE schemaname=$1 AND sequencename=$2
;
-- statement 10.1  PostgreTableConstraintBase.java:165 (a constraint's definition, for the table's DDL)
-- params: 20
SELECT pg_catalog.pg_get_constraintdef($1)
;
-- statement 10.3  PostgreIndex.java:286 (an index's definition, for the table's DDL)
-- params: 20
SELECT pg_catalog.pg_get_indexdef($1)
;
-- statement 10.4  PostgreTableReal.java:310 RuleCache (the table's oid written in the text)
-- params: none
SELECT r.oid,r.*, pg_get_ruledef(r.oid) AS definition
FROM pg_rewrite r
WHERE r.ev_class=16671 AND r.rulename <> '_RETURN'::name
;
-- statement 10.5  PostgreTable.java:588 getPolicies
-- params: 1043,1043
select * from pg_catalog.pg_policies where schemaname=$1 and tablename=$2
;
-- statement R1  PostgreDataTypeCache.java:200 (a schema's data types: 1.12 by a schema, the Data types folder)
-- params: 20
SELECT t.oid,t.*,c.relkind,format_type(nullif(t.typbasetype, 0), t.typtypmod) as base_type_name, d.description
FROM pg_catalog.pg_type t
LEFT OUTER JOIN pg_catalog.pg_type et ON et.oid=t.typelem 
LEFT OUTER JOIN pg_catalog.pg_class c ON c.oid=t.typrelid
LEFT OUTER JOIN pg_catalog.pg_description d ON t.oid=d.objoid
WHERE t.typname IS NOT NULL
AND (c.relkind IS NULL OR c.relkind = 'c') AND (et.typcategory IS NULL OR et.typcategory <> 'C')
AND t.typnamespace=$1 
;
-- statement R2  PostgreSchema.java:1386 ProceduresCache (a schema's functions, the Functions folder)
-- params: 20
SELECT p.oid as poid,p.*,pg_catalog.pg_get_expr(p.proargdefaults, 0) as arg_defaults,d.description
FROM pg_catalog.pg_proc p
LEFT OUTER JOIN pg_catalog.pg_description d ON d.objoid=p.oid and d.classoid='pg_proc'::regclass  AND d.objsubid = 0
WHERE p.pronamespace=$1
ORDER BY p.proname
;
-- statement R3  PostgreSchema.java:818 AggregateCache (a schema's aggregates, the Aggregate functions folder)
-- params: 20
SELECT p.oid AS proc_oid,p.proname AS proc_name,a.*
FROM pg_catalog.pg_aggregate a,pg_catalog.pg_proc p
WHERE p.oid=a.aggfnoid AND p.pronamespace=$1
ORDER BY p.proname
;
-- statement R4  PostgreDatabase.java:1208 CollationCache (the collations, for a table's properties)
-- params: none
SELECT c.oid,c.* FROM pg_catalog.pg_collation c 
ORDER BY c.oid
;
-- statement R5  PostgreDatabase.java:1326 EventTriggersCache (the Event triggers folder)
-- params: none
SELECT pet.*, d.description FROM pg_catalog.pg_event_trigger pet
LEFT OUTER JOIN pg_catalog.pg_description d ON pet."oid" = d.objoid
;
-- statement R6  PostgreDatabase.java:1367 PublicationCache (the Publications folder)
-- params: none
SELECT p.*, pg_catalog.obj_description(p.oid, 'pg_publication') AS description FROM pg_catalog.pg_publication p ORDER BY p.pubname
;
-- statement R7  PostgreDatabase.java:1399 SubscriptionCache (the Subscriptions folder)
-- params: 20
SELECT s.oid, s.subname, s.subowner, s.subenabled, s.subbinary, s.substream, s.subslotname, s.subsynccommit, s.subpublications, s.subtwophasestate, pg_catalog.shobj_description(s.oid, 'pg_subscription') AS description FROM pg_catalog.pg_subscription s WHERE s.subdbid=$1 ORDER BY s.subname
;
-- statement 9.1  PostgreDatabase.java:1128 RoleCache (the roles, for a table's or a sequence's owner)
-- params: none
SELECT a.oid,a.*,pd.description FROM pg_catalog.pg_roles a 
left join pg_catalog.pg_shdescription pd on a.oid = pd.objoid
ORDER BY a.rolname
;
-- statement 9.2  PostgreDatabase.java:1283 TablespaceCache (the tablespaces, for a table's properties)
-- params: none
SELECT t.oid,t.*,pg_tablespace_location(t.oid) loc
FROM pg_catalog.pg_tablespace t 
ORDER BY t.oid
;
-- statement R8  PostgreDatabase.java:1424 ExtensionCache (the database's Extensions folder)
-- params: none
SELECT 
 e.oid,
 cfg.tbls,
  n.nspname as schema_name,
 e.* 
FROM 
 pg_catalog.pg_extension e 
 join pg_namespace n on n.oid =e.extnamespace
 left join  (
         select
            ARRAY_AGG(ns.nspname || '.' ||  cls.relname) tbls, oid_ext
          from
            (
            select
                unnest(e1.extconfig) oid , e1.oid oid_ext
            from
                pg_catalog.pg_extension e1 ) c 
                join    pg_class cls on cls.oid = c.oid 
                join pg_namespace ns on ns.oid = cls.relnamespace
            group by oid_ext        
         ) cfg on cfg.oid_ext = e.oid
ORDER BY e.oid
;
-- statement R9  PostgreDependency.java:303 (a table's Dependencies tab; refused, docs/m3-engine.md 6ff)
-- params: 20
SELECT DISTINCT dep.deptype, dep.classid, dep.objid, cl.relkind, attr.attname,pg_get_expr(ad.adbin, ad.adrelid) adefval,
    CASE WHEN cl.relkind IS NOT NULL THEN cl.relkind::text || COALESCE(dep.objsubid::text, '')::text
        WHEN tg.oid IS NOT NULL THEN 'T'::text
        WHEN ty.oid IS NOT NULL THEN 'y'::text
        WHEN ns.oid IS NOT NULL THEN 'n'::text
        WHEN pr.oid IS NOT NULL THEN 'p'::text
        WHEN la.oid IS NOT NULL THEN 'l'::text
        WHEN rw.oid IS NOT NULL THEN 'R'::text
        WHEN co.oid IS NOT NULL THEN 'C'::text || contype::text
        WHEN ad.oid IS NOT NULL THEN 'A'::text
        ELSE ''
    END AS type,
    COALESCE(coc.relname, clrw.relname, tgr.relname) AS ownertable,
    CASE WHEN cl.relname IS NOT NULL AND att.attname IS NOT NULL THEN cl.relname || '.' || att.attname
    ELSE COALESCE(cl.relname, co.conname, pr.proname, tg.tgname, ty.typname, la.lanname, rw.rulename, ns.nspname)
    END AS refname,
    COALESCE(nsc.nspname, nso.nspname, nsp.nspname, nst.nspname, nsrw.nspname, tgrn.nspname) AS nspname
FROM pg_depend dep
LEFT JOIN pg_class cl ON dep.objid=cl.oid
LEFT JOIN pg_attribute att ON dep.objid=att.attrelid AND dep.objsubid=att.attnum
LEFT JOIN pg_namespace nsc ON cl.relnamespace=nsc.oid
LEFT JOIN pg_proc pr ON dep.objid=pr.oid
LEFT JOIN pg_namespace nsp ON pr.pronamespace=nsp.oid
LEFT JOIN pg_trigger tg ON dep.objid=tg.oid
LEFT JOIN pg_class tgr ON tg.tgrelid=tgr.oid
LEFT JOIN pg_namespace tgrn ON tgr.relnamespace=tgrn.oid
LEFT JOIN pg_type ty ON dep.objid=ty.oid
LEFT JOIN pg_namespace nst ON ty.typnamespace=nst.oid
LEFT JOIN pg_constraint co ON dep.objid=co.oid
LEFT JOIN pg_class coc ON co.conrelid=coc.oid
LEFT JOIN pg_namespace nso ON co.connamespace=nso.oid
LEFT JOIN pg_rewrite rw ON dep.objid=rw.oid
LEFT JOIN pg_class clrw ON clrw.oid=rw.ev_class
LEFT JOIN pg_namespace nsrw ON clrw.relnamespace=nsrw.oid
LEFT JOIN pg_language la ON dep.objid=la.oid
LEFT JOIN pg_namespace ns ON dep.objid=ns.oid
LEFT JOIN pg_attrdef ad ON ad.oid=dep.objid
LEFT JOIN pg_attribute attr ON attr.attrelid=ad.adrelid and attr.attnum=ad.adnum
WHERE dep.refobjid=$1
ORDER BY type
;
