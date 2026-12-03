(() => {
  'use strict';

  const currentGroup = new WeakMap();
  const visibleCategoryCount = 6;
  const count = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 0});
  const money = new Intl.NumberFormat('zh-CN', {style: 'currency', currency: 'CNY', maximumFractionDigits: 2});
  const moneyAxis = new Intl.NumberFormat('zh-CN', {style: 'currency', currency: 'CNY', notation: 'compact', maximumFractionDigits: 1});
  const percent = new Intl.NumberFormat('zh-CN', {style: 'percent', maximumFractionDigits: 1});
  const finite = value => Number.isFinite(value) && value >= 0;
  const element = (tag, className, label) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (label !== undefined) node.textContent = label;
    return node;
  };

  function axisMax(values, floor) {
    const max = Math.max(floor, ...values.filter(finite));
    const step = 10 ** Math.floor(Math.log10(max / 4));
    return Math.ceil(max / (step * 4)) * step * 4;
  }

  function chart(title, rows, {share, value, format, rateLabel, empty,
    barValue = 'product_count', barFormat = count, barLabel = '商品数'}) {
    const panel = element('section', 'wb-distribution');
    panel.append(element('h4', 'wb-distribution-title', title));
    if (!rows.some(row => finite(row[share]) && finite(row[barValue]))) {
      panel.append(element('p', 'wb-distribution-empty', empty));
      return panel;
    }

    const legend = element('p', 'wb-distribution-legend');
    legend.append(element('span', 'wb-distribution-count-key', barLabel), element('span', 'wb-distribution-line-key', rateLabel));
    panel.append(legend);

    const countMax = axisMax(rows.map(row => row[barValue]), 4);
    const shareMax = Math.min(1, Math.ceil(Math.max(.04, ...rows.map(row => finite(row[share]) ? row[share] : 0)) * 10) / 10);
    const frame = element('div', 'wb-distribution-frame');
    const left = element('div', 'wb-distribution-axis');
    const right = element('div', 'wb-distribution-axis');
    left.setAttribute('aria-hidden', 'true');
    right.setAttribute('aria-hidden', 'true');
    for (const step of [4, 3, 2, 1, 0]) {
      left.append(element('span', '', barFormat.format(countMax * step / 4)));
      right.append(element('span', '', percent.format(shareMax * step / 4)));
    }

    const plot = element('div', 'wb-distribution-plot');
    plot.style.setProperty('--band-count', rows.length);
    const plotArea = element('div', 'wb-distribution-plot-area');
    const xLabels = element('div', 'wb-distribution-labels');
    xLabels.style.setProperty('--band-count', rows.length);
    xLabels.setAttribute('aria-hidden', 'true');
    const rails = element('div', 'wb-distribution-rails');
    rails.setAttribute('aria-hidden', 'true');
    for (let index = 0; index < 5; index++) rails.append(element('i'));
    plot.append(rails);

    const detail = element('p', 'wb-distribution-detail');
    const points = rows.map((row, index) => finite(row[share]) ? {
      x: (index + .5) / rows.length * 100,
      y: (1 - row[share] / shareMax) * 100
    } : null);
    points.slice(1).forEach((end, index) => {
      const start = points[index];
      if (!start || !end) return;
      const segment = element('i', 'wb-distribution-segment');
      segment.setAttribute('aria-hidden', 'true');
      segment.style.clipPath = `polygon(${start.x}% calc(${start.y}% - 1.25px), ${end.x}% calc(${end.y}% - 1.25px), ${end.x}% calc(${end.y}% + 1.25px), ${start.x}% calc(${start.y}% + 1.25px))`;
      plot.append(segment);
    });

    const labels = rows.map(row => [
      row.label,
      barValue === 'product_count' ? null : `${count.format(row.product_count)} 件商品`,
      finite(row[barValue]) ? `${barLabel} ${barFormat.format(row[barValue])}` : `${barLabel}未披露`,
      finite(row[share]) ? `${rateLabel} ${percent.format(row[share])}` : `${rateLabel}未披露`,
      value && finite(row[value]) && value !== barValue
        ? `${title.includes('销售额') ? '估算销售额 ' : ''}${format.format(row[value])}` : null,
    ].filter(Boolean).join(' · '));
    let active = rows.reduce((highest, row, index) => (row[share] ?? -1) > (rows[highest][share] ?? -1) ? index : highest, 0);
    const controls = [];
    const show = index => {
      controls[active].removeAttribute('data-highlight');
      active = index;
      controls[index].dataset.highlight = 'true';
      detail.textContent = labels[index];
    };
    rows.forEach((row, index) => {
      const column = element('button', 'wb-distribution-band');
      column.type = 'button';
      column.setAttribute('aria-label', labels[index]);
      const bar = element('i', 'wb-distribution-bar');
      bar.style.height = `${row[barValue] / countMax * 100}%`;
      bar.setAttribute('aria-hidden', 'true');
      column.append(bar);
      if (points[index]) {
        const point = element('i', 'wb-distribution-point');
        point.style.top = `${points[index].y}%`;
        point.setAttribute('aria-hidden', 'true');
        column.append(point);
      }
      column.addEventListener('pointerenter', () => show(index));
      column.addEventListener('focus', () => show(index));
      column.addEventListener('click', () => show(index));
      controls.push(column);
      plot.append(column);
      const compactLabel = row.label.replace(/\s*元以上$/, '+').replace(/\s*元$/, '');
      const xLabel = element('span', '', compactLabel);
      xLabel.title = row.label;
      xLabels.append(xLabel);
    });
    show(active);
    plotArea.append(plot, xLabels);
    frame.append(left, plotArea, right);
    panel.append(frame, detail);
    return panel;
  }

  function categoryShare(categories, total, openProducts) {
    const panel = element('section', 'wb-commerce-share');
    panel.append(element('h4', 'wb-distribution-title', '品类占比'));
    const segments = [...categories.slice(0, visibleCategoryCount)];
    const remaining = total - segments.reduce((sum, item) => sum + item.count, 0);
    if (remaining > 0) segments.push({label: '其余品类', count: remaining, combined: true});
    const strip = element('div', 'wb-commerce-share-strip');
    strip.setAttribute('aria-hidden', 'true');
    const list = element('ul', 'wb-commerce-share-list');
    for (const [index, item] of segments.entries()) {
      const share = item.count / total;
      const width = percent.format(share);
      const segment = element('span', 'wb-commerce-share-color');
      segment.dataset.segment = index;
      segment.style.flexBasis = `${share * 100}%`;
      strip.append(segment);

      const row = element('li');
      const canOpen = openProducts && !item.combined;
      const entry = element(canOpen ? 'button' : 'div', 'wb-commerce-share-entry');
      if (canOpen) {
        entry.type = 'button';
        entry.setAttribute('aria-haspopup', 'dialog');
        entry.setAttribute('aria-label', `查看${item.label}商品，${count.format(item.source_count ?? item.count)} 件，占 ${width}`);
        entry.addEventListener('click', () => openProducts(item.label));
      }
      const swatch = element('i', 'wb-commerce-share-color');
      swatch.dataset.segment = index;
      swatch.setAttribute('aria-hidden', 'true');
      entry.append(swatch, element('span', '', item.label), element('span', 'wb-commerce-share-value', width));
      row.append(entry);
      list.append(row);
    }
    panel.append(strip, list);
    return panel;
  }

  function priceHeatmap(rows, openProducts) {
    const panel = element('section', 'wb-commerce-heatmap');
    const heading = element('div', 'wb-commerce-heatmap-heading');
    heading.append(element('h4', 'wb-distribution-title', '品类 × 价格带'));
    const highest = Math.max(...rows.flatMap(row => row.bands.map(band => band.count)));
    const legend = element('div', 'wb-commerce-heatmap-key');
    legend.append(element('span', '', '商品数'), element('span', '', '少'));
    for (let level = 1; level <= 5; level++) {
      const swatch = element('i');
      swatch.dataset.level = level;
      swatch.setAttribute('aria-hidden', 'true');
      legend.append(swatch);
    }
    legend.append(element('span', '', '多'));
    heading.append(legend);

    const scroll = element('div', 'wb-commerce-heatmap-scroll');
    const table = element('table', 'wb-commerce-heatmap-table');
    table.setAttribute('aria-label', '各品类的人民币价格带商品数');
    const titleRow = table.createTHead().insertRow();
    const categoryTitle = element('th', '', '品类 / 元');
    categoryTitle.scope = 'col';
    titleRow.append(categoryTitle);
    for (const band of rows[0].bands) {
      const title = element('th', '', band.label.endsWith('以上') ? '100+' : band.label.replace(/\s*元$/, ''));
      title.scope = 'col';
      title.title = band.label;
      titleRow.append(title);
    }

    const primaryRows = table.createTBody();
    const moreRows = table.createTBody();
    moreRows.hidden = true;
    rows.forEach((item, index) => {
      const row = (index < visibleCategoryCount ? primaryRows : moreRows).insertRow();
      const name = element('th', '', item.category);
      name.scope = 'row';
      row.append(name);
      for (const band of item.bands) {
        const cell = row.insertCell();
        const clickable = openProducts && band.count > 0;
        const tile = element(clickable ? 'button' : 'span', 'wb-commerce-heatmap-tile', count.format(band.count));
        tile.dataset.level = band.count ? Math.ceil(5 * Math.sqrt(band.count / highest)) : 0;
        if (clickable) {
          tile.type = 'button';
          tile.setAttribute('aria-haspopup', 'dialog');
          const label = `查看${item.category}，${band.label}，${count.format(band.source_count ?? band.count)} 件商品`;
          tile.setAttribute('aria-label', label);
          tile.title = label;
          tile.addEventListener('click', () => openProducts(item.category, band.id));
        }
        cell.append(tile);
      }
    });
    scroll.append(table);
    panel.append(heading, scroll);
    if (rows.length > visibleCategoryCount) {
      const expandLabel = `展开全部 ${count.format(rows.length)} 个品类`;
      const toggle = element('button', 'wb-commerce-heatmap-more', expandLabel);
      toggle.type = 'button';
      toggle.setAttribute('aria-expanded', 'false');
      toggle.addEventListener('click', () => {
        moreRows.hidden = !moreRows.hidden;
        toggle.setAttribute('aria-expanded', String(!moreRows.hidden));
        toggle.textContent = moreRows.hidden ? expandLabel : '收起品类';
      });
      heading.append(toggle);
    }
    return panel;
  }

  const groupKey = (group, index) => group.id || String(index);
  const windowLabel = group => {
    if (group.sales_period_start && group.sales_period_end) return `${group.sales_period_start} 至 ${group.sales_period_end}`;
    const value = group.sales_window;
    return ({all_time: '累计', lifetime: '累计', cumulative: '累计', monthly: '月度', '30d': '近30天', '7d': '近7天', unknown: '周期未披露', unspecified: '周期未披露'}[value] || value || '周期未披露');
  };
  const modeLabel = value => ({exact: '可核对数值', displayed: '平台展示数值', lower_bound: '展示下限'}[value] || '');

  function productRanking(rows, group, scope) {
    const panel = element('section', 'wb-product-ranking');
    panel.append(element('h4', '', '商品销售额排行榜 · TOP 10'));
    const metric = group?.metric_label || '销量';
    const normalWindow = value => ['','unknown','unspecified','none','unavailable'].includes(String(value || '').toLowerCase())
      ? 'unspecified' : String(value).toLowerCase();
    const ranked = rows.filter(row => group && finite(row.sales) && finite(row.price)
      && (row.sales_group_id ? row.sales_group_id === group.id
        : !Object.prototype.hasOwnProperty.call(row, 'sales_group_id')
          && row.platform === group.platform
          && String(row.sales_metric || 'unspecified').toLowerCase() === group.sales_metric
          && normalWindow(row.sales_window) === normalWindow(group.sales_window)
          && (group.mode === 'displayed' || Boolean(row.sales_is_lower_bound) === (group.mode === 'lower_bound'))))
      .map(row => ({...row, estimatedRevenue: Math.round(row.price * row.sales * 100) / 100}))
      .sort((a, b) => b.estimatedRevenue - a.estimatedRevenue || b.sales - a.sales || String(a.name).localeCompare(String(b.name), 'zh-CN'));
    panel.append(element('p', 'wb-commerce-scope-note',
      `${scope} · ${group?.platform_label || ''} · ${metric} · ${group ? windowLabel(group) : ''}；按商品单价 × 平台显示数值估算，非实际成交额。`));
    if (!ranked.length) {
      panel.append(element('p', 'wb-distribution-empty', '当前统计口径缺少有效单价或销量，无法计算销售额排行。'));
      return panel;
    }
    const list = element('ol', 'wb-product-ranking-list');
    const maxRevenue = Math.max(1, ranked[0].estimatedRevenue);
    ranked.slice(0, 10).forEach((item, index) => {
      const row = element('li', 'wb-product-ranking-row');
      const name = element('strong', '', item.name || '未命名商品');
      name.title = item.name || '';
      const numericPrice = finite(item.price) ? item.price : null;
      row.append(element('span', 'wb-product-rank', `TOP ${String(index + 1).padStart(2, '0')}`), name,
        element('span', '', `估算销售额 ${item.sales_is_lower_bound ? '≥' : ''}${money.format(item.estimatedRevenue)}`),
        element('span', '', `单价 ${money.format(numericPrice)} · ${metric} ${item.sales_is_lower_bound ? '≥' : ''}${count.format(item.sales)}`));
      try {
        const url = new URL(item.url);
        if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) {
          const link = element('a', 'wb-product-ranking-source', '查看商品');
          link.href = url.href;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.setAttribute('aria-label', `查看商品：${item.name}`);
          row.append(link);
        }
      } catch { /* An archived row may lack a public listing URL. */ }
      row.style.setProperty('--ranking-fill', `${item.estimatedRevenue / maxRevenue * 100}%`);
      list.append(row);
    });
    panel.append(list);
    return panel;
  }

  function render(host, ecommerce, {openProducts, rankingScope = '当前已加载样本'} = {}) {
    host.classList.add('wb-commerce-distributions');
    host.replaceChildren();
    if (!ecommerce?.all_total) {
      currentGroup.delete(host);
      return;
    }

    const data = ecommerce.charts || {};
    const legacyBands = ecommerce.price_bands || [];
    const priced = data.priced_product_count ?? legacyBands.reduce((sum, row) => sum + row.count, 0);
    const priceBands = data.price_bands || legacyBands.map(row => ({label: row.label, product_count: row.count, product_share: priced ? row.count / priced : null}));
    const salesGroups = data.sales_groups || [];
    const top = element('div', 'wb-distributions-heading');
    top.append(element('h4', '', '价格带分布'));
    const grid = element('div', 'wb-distributions-grid');
    const note = element('p', 'wb-distribution-coverage');
    const optionGroup = element('div', 'wb-distribution-options');
    const options = element('select', 'wb-distribution-select');
    options.setAttribute('aria-label', '销量统计口径');
    const label = element('label', '', '销量统计口径');
    label.append(options);
    for (const [index, group] of salesGroups.entries()) {
      const metricLabel = group.mode === 'displayed' ? '销量／付款人数' : group.metric_label;
      const option = element('option', '', [group.platform_label, metricLabel, windowLabel(group), modeLabel(group.mode)].filter(Boolean).join(' · '));
      option.value = groupKey(group, index);
      options.append(option);
    }
    if (salesGroups.length) optionGroup.append(label);
    top.append(optionGroup);
    host.append(top, grid, note);
    const rankingHost = element('div', 'wb-product-ranking-host');
    if (ecommerce.rows?.length) host.append(rankingHost);

    const categories = ecommerce.categories || [];
    const categoryBands = data.category_price_bands || [];
    if (categories.length || categoryBands.length) {
      const comparisons = element('div', 'wb-commerce-cross-sections');
      if (categoryBands.length && priced) comparisons.append(priceHeatmap(categoryBands, openProducts));
      if (categories.length) comparisons.append(categoryShare(categories, ecommerce.all_total, openProducts));
      if (comparisons.childElementCount) host.append(comparisons);
    }

    function paint(group) {
      const bands = group?.bands || [];
      const revenueBands = bands.map(row => ({...row, product_count: row.revenue_product_count ?? row.product_count}));
      const salesTitle = ({付款人数:'付款人数分布',订单数:'订单数分布'})[group?.metric_label] || '销量分布';
      const salesRate = ({付款人数:'付款人数占比',订单数:'订单数占比',销售件数:'销量占比'})[group?.metric_label] || '展示数值占比';
      grid.replaceChildren(
        chart('市场价格分布', priceBands, {share: 'product_share', rateLabel: '商品占比', empty: '暂无可分档的人民币价格。'}),
        chart(salesTitle, bands, {share: 'sales_share', value: 'sales', format: count, rateLabel: salesRate,
          barValue: 'sales', barLabel: group?.metric_label || '销量',
          empty: group?.sales_total === 0 ? '所选口径合计为 0，无法计算占比。' : '暂无同平台、同统计口径的销量数据。'}),
        chart('销售额分布（估算）', revenueBands, {share: 'revenue_share', value: 'estimated_revenue', format: money, rateLabel: '估算销售额占比',
          barValue: 'estimated_revenue', barFormat: moneyAxis, barLabel: '估算销售额',
          empty: group?.estimated_revenue_total === 0 ? '所选口径估算销售额合计为 0，无法计算占比。' : '暂无可用于估算的销量与价格带。'}),
      );
      const coverage = [`有效价格 ${count.format(priced)} / ${count.format(ecommerce.all_total)} 件`];
      if(data.distribution_presentation?.mode==='illustrative')coverage.unshift(`演示分布（仅作展示）：${data.distribution_presentation.peak_band}设为峰值，原始明细不变；销售额按销量口径 × 价格带代表价估算，非实际成交额`);
      if (group) {
        coverage.push(`所选口径纳入 ${count.format(group.product_count)} 件`);
        if (group.mode === 'lower_bound') coverage.push('销量按平台展示下限计算');
        if (group.mode === 'displayed') coverage.push('占比按平台展示值计算');
      }
      note.textContent = coverage.join(' · ');
      if (ecommerce.rows?.length) rankingHost.replaceChildren(productRanking(ecommerce.rows, group, rankingScope));
    }

    const groupIndex = Math.max(0, salesGroups.findIndex((item, index) => groupKey(item, index) === currentGroup.get(host)));
    if (salesGroups.length) {
      options.selectedIndex = groupIndex;
      options.addEventListener('change', () => {
        currentGroup.set(host, options.value);
        paint(salesGroups[options.selectedIndex]);
      });
    }
    paint(salesGroups[groupIndex]);
  }

  window.workbenchCommerce = {render};
})();
