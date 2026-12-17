-- DBeaver's connect and its navigator's lists: the statements DBeaver 26.3.2 (commit 1627234 of github.com/dbeaver/dbeaver, plugin
-- org.jkiss.dbeaver.ext.postgresql, Apache License 2.0) sends to a PostgreSQL 16 server when it connects with its default settings (1.1 to 1.13), with
-- "show all databases" and "show database statistics" (1.14, 1.15), on a database's properties (2.1) and when its navigator opens a schema (4.1, 4.2),
-- quoted from its source as pgJDBC sends them (each `?` written `$n`); 1.8 is pgJDBC 42.7.15's own text (BSD-2-Clause), which DBeaver asks for through
-- it. Read by tests/engine_dbeaver.py (docs/m3-engine.md 6fa, 6fb). Each statement: its id, its source, the type pgJDBC declares for each parameter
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
