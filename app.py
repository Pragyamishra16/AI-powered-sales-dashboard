from flask import Flask, jsonify, request, Response, send_from_directory
import duckdb
import os
import csv
import io

BASE = os.path.dirname(os.path.abspath(__file__))
CLEAN = os.path.join(BASE, 'data', 'cleaned_sales.csv')
RAW = os.path.join(BASE, 'data', 'raw_combined.csv')
QUALITY = os.path.join(BASE, 'data', 'data_quality_summary.csv')

app = Flask(__name__, static_folder='static', static_url_path='/static')


def con():
    db = duckdb.connect(database=':memory:', config={'threads':'4'})
    db.execute("CREATE VIEW sales AS SELECT * FROM read_csv_auto('%s', header=true, sample_size=-1)" % CLEAN.replace("'","''"))
    return db


def esc(value):
    return str(value).replace("'", "''")


def filters(args):
    clauses=[]
    if args.get('from'):
        clauses.append("CAST(InvoiceDate AS TIMESTAMP) >= CAST('%s' AS TIMESTAMP)" % esc(args['from'] + ' 00:00:00'))
    if args.get('to'):
        clauses.append("CAST(InvoiceDate AS TIMESTAMP) <= CAST('%s' AS TIMESTAMP)" % esc(args['to'] + ' 23:59:59'))
    for key, col in [('country','Country'),('customer','CAST("Customer ID" AS VARCHAR)'),('product','StockCode')]:
        value=args.get(key)
        if value:
            clauses.append("%s = '%s'" % (col, esc(value)))
    if args.get('year'):
        clauses.append("CAST(Year AS INTEGER) = %s" % int(args['year']))
    if args.get('quarter'):
        clauses.append("Quarter = '%s'" % esc(args['quarter']))
    return (' WHERE ' + ' AND '.join(clauses)) if clauses else ''


def scalar(db, sql):
    row=db.execute(sql).fetchone()
    return 0 if row is None or row[0] is None else row[0]

@app.route('/')
def index():
    return send_from_directory('static', 'index.html')

@app.route('/api/options')
def options():
    db=con()
    def vals(col):
        return [r[0] for r in db.execute("SELECT DISTINCT %s AS v FROM sales WHERE %s IS NOT NULL ORDER BY 1" % (col,col)).fetchall()]
    period=db.execute("SELECT CAST(MIN(InvoiceDate) AS DATE), CAST(MAX(InvoiceDate) AS DATE) FROM sales").fetchone()
    result={'countries':vals('Country'),'years':[str(v) for v in vals('Year')],'quarters':vals('Quarter'),'products':vals('StockCode'),'customers':[str(int(v)) for v in vals('CAST("Customer ID" AS INTEGER)') if v is not None],'period':[str(period[0]),str(period[1])]}
    db.close()
    return jsonify(result)

@app.route('/api/overview')
def overview():
    db=con(); where=filters(request.args)
    revenue=scalar(db,"SELECT ROUND(SUM(Revenue),2) FROM sales"+where)
    units=scalar(db,"SELECT ROUND(SUM(Quantity),0) FROM sales"+where)
    orders=scalar(db,"SELECT COUNT(DISTINCT Invoice) FROM sales"+where)
    customers=scalar(db,'SELECT COUNT(DISTINCT "Customer ID") FROM sales'+where)
    aov=revenue/orders if orders else 0
    asp=revenue/units if units else 0

    prev=None
    if request.args.get('from') and request.args.get('to'):
        import datetime
        start=datetime.date.fromisoformat(request.args['from']); end=datetime.date.fromisoformat(request.args['to'])
        days=(end-start).days+1
        prev_end=start-datetime.timedelta(days=1); prev_start=prev_end-datetime.timedelta(days=days-1)
        prevargs=request.args.to_dict(); prevargs['from']=str(prev_start); prevargs['to']=str(prev_end)
        pw=filters(prevargs)
        pr=scaler=scalar(db,"SELECT ROUND(SUM(Revenue),2) FROM sales"+pw)
        po=scalar(db,"SELECT COUNT(DISTINCT Invoice) FROM sales"+pw)
        pc=scalar(db,'SELECT COUNT(DISTINCT "Customer ID") FROM sales'+pw)
        pu=scalar(db,"SELECT ROUND(SUM(Quantity),0) FROM sales"+pw)
        prev={'revenue':pr,'orders':po,'customers':pc,'units':pu,'aov':pr/po if po else 0}

    def trend(col, amount_sql='SUM(Revenue)', extra=''):
        rows=db.execute("SELECT CAST("+col+" AS VARCHAR), ROUND("+amount_sql+",2) FROM sales"+where+" GROUP BY "+col+" ORDER BY "+col+" LIMIT 24").fetchall()
        return [{'label':r[0],'value':float(r[1])} for r in rows]

    monthly=trend('Month')
    countries=[{'label':r[0],'value':float(r[1])} for r in db.execute("SELECT Country, ROUND(SUM(Revenue),2) FROM sales"+where+" GROUP BY Country ORDER BY 2 DESC LIMIT 10").fetchall()]
    products=[{'label':r[0],'value':float(r[1])} for r in db.execute("SELECT Description, ROUND(SUM(Revenue),2) FROM sales"+where+" GROUP BY Description ORDER BY 2 DESC LIMIT 10").fetchall()]
    customers_top=[{'label':str(r[0]),'value':float(r[1])} for r in db.execute('SELECT "Customer ID", ROUND(SUM(Revenue),2) FROM sales'+where+(' AND ' if where else ' WHERE ')+'"Customer ID" IS NOT NULL GROUP BY "Customer ID" ORDER BY 2 DESC LIMIT 10').fetchall()]
    db.close()
    return jsonify({'kpis':{'revenue':revenue,'orders':orders,'customers':customers,'units':units,'aov':aov,'asp':asp},'previous':prev,'monthly':monthly,'countries':countries,'products':products,'customers':customers_top})

@app.route('/api/trend')
def trend():
    db=con(); where=filters(request.args)
    gran=request.args.get('granularity','month')
    col={'month':'Month','year':'CAST(Year AS VARCHAR)','quarter':'Quarter','day':'CAST(InvoiceDate AS DATE)'}[gran]
    revenue=db.execute("SELECT CAST("+col+" AS VARCHAR), ROUND(SUM(Revenue),2), COUNT(DISTINCT Invoice), ROUND(SUM(Quantity),0) FROM sales"+where+" GROUP BY "+col+" ORDER BY "+col).fetchall()
    db.close()
    return jsonify([{'label':r[0],'revenue':float(r[1]),'orders':int(r[2]),'units':int(r[3])} for r in revenue])

@app.route('/api/dimension')
def dimension():
    db=con(); where=filters(request.args)
    dim=request.args.get('dim','Country')
    allowed={
        'Country':'Country',
        'Product':'Description',
        'Customer':'CAST("Customer ID" AS VARCHAR)',
        'Month':'Month',
        'Year':'CAST(Year AS VARCHAR)',
        'Quarter':'Quarter'
    }
    col=allowed.get(dim,'Country')
    sql="SELECT "+col+", ROUND(SUM(Revenue),2), COUNT(DISTINCT Invoice), ROUND(SUM(Quantity),0), COUNT(DISTINCT CASE WHEN \"Customer ID\" IS NOT NULL THEN \"Customer ID\" END) FROM sales"+where+" GROUP BY "+col+" HAVING "+col+" IS NOT NULL ORDER BY 2 DESC LIMIT 50"
    rows=db.execute(sql).fetchall(); db.close()
    return jsonify([{'label':r[0],'revenue':float(r[1]),'orders':int(r[2]),'units':int(r[3]),'customers':int(r[4])} for r in rows])

@app.route('/api/quality')
def quality():
    import pandas as pd
    q=pd.read_csv(os.path.join(BASE,'data','data_quality_summary.csv'))
    counts={r.Metric:int(r.Count) for r in q.itertuples()}
    source=counts['Source records']; valid=counts['Valid sales line records']; duplicates=counts['Exact duplicate records']
    excluded=source-valid
    completeness=(valid/source*100) if source else 0
    return jsonify({'source':source,'valid':valid,'duplicates':duplicates,'excluded':excluded,'completeness':completeness,'counts':counts})

@app.route('/api/insights')
def insights():
    db=con(); where=filters(request.args)
    total=scalar(db,"SELECT SUM(Revenue) FROM sales"+where)
    top=db.execute("SELECT Description, ROUND(SUM(Revenue),2) FROM sales"+where+" GROUP BY Description ORDER BY 2 DESC LIMIT 1").fetchone()
    country=db.execute("SELECT Country, ROUND(SUM(Revenue),2) FROM sales"+where+" GROUP BY Country ORDER BY 2 DESC LIMIT 1").fetchone()
    customer_clause=(' AND ' if where else ' WHERE ')+'"Customer ID" IS NOT NULL'
    customer=db.execute("SELECT CAST(\"Customer ID\" AS VARCHAR), ROUND(SUM(Revenue),2) FROM sales"+where+customer_clause+" GROUP BY \"Customer ID\" ORDER BY 2 DESC LIMIT 1").fetchone()
    months=db.execute("SELECT Month, ROUND(SUM(Revenue),2) FROM sales"+where+" GROUP BY Month ORDER BY Month").fetchall()
    top_share=(top[1]/total*100) if top and total else 0
    country_share=(country[1]/total*100) if country and total else 0
    customer_share=(customer[1]/total*100) if customer and total else 0
    trend_note='Insufficient monthly history for a trend comparison'
    trend_value=0
    if len(months)>=2:
        trend_value=(months[-1][1]-months[-2][1])/months[-2][1]*100 if months[-2][1] else 0
        trend_note=('rose' if trend_value>=0 else 'fell')+' {:.1f}% from the prior month'.format(abs(trend_value))
    result=[]
    if top:
        result.append({'type':'opportunity','title':'Highest-value product opportunity','text':top[0].title(),'metric':'£{:,.0f}'.format(top[1])+' revenue','detail':'Contributes {:.1f}% of revenue in the selected view. Protect availability and review its repeat-purchase potential.'.format(top_share)})
    if country:
        result.append({'type':'positive','title':'Geographic concentration','text':country[0]+' leads the selected period','metric':'{:.1f}% of revenue'.format(country_share),'detail':'£{:,.0f} revenue indicates the strongest market, while supporting lower-risk expansion testing elsewhere.'.format(country[1])})
    if customer:
        result.append({'type':'risk','title':'Customer concentration watch','text':'Top identified customer: '+customer[0],'metric':'{:.1f}% share'.format(customer_share),'detail':'The largest customer generated £{:,.0f}. Avoid over-reliance by monitoring retention and cross-sell activity.'.format(customer[1])})
    result.append({'type':'trend','title':'Latest monthly movement','text':trend_note,'metric':'{:+.1f}%'.format(trend_value),'detail':'Comparison is the final available month against the preceding month in the current selection.'})
    db.close()
    return jsonify(result)

@app.route('/api/export')
def export():
    db=con(); where=filters(request.args)
    rows=db.execute("SELECT Invoice,StockCode,Description,Quantity,InvoiceDate,Price,\"Customer ID\",Country,Revenue,Year,Quarter,Month,MonthName,OutlierFlag FROM sales"+where+" LIMIT 100000").fetchall()
    cols=['Invoice','StockCode','Description','Quantity','InvoiceDate','Price','Customer ID','Country','Revenue','Year','Quarter','Month','MonthName','OutlierFlag']
    sio=io.StringIO(); w=csv.writer(sio); w.writerow(cols); w.writerows(rows)
    return Response(sio.getvalue(),mimetype='text/csv',headers={'Content-Disposition':'attachment; filename=sales_intelligence_filtered.csv'})

if __name__=='__main__':
    app.run(host='0.0.0.0',port=5000,debug=False)
