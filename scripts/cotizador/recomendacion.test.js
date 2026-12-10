import assert from 'node:assert/strict';
import { test } from 'node:test';
import { aplicarAbstencionConservadora, encontrarModeloAceptado, mayorCapacidadAprobada, recomendar } from '../../src/modules/cotizador/recomendacion.js';
import { calcular } from '../../src/modules/cotizador/calculo.js';

const ficha = { id:1, desde:2010, hasta:2020, verificada:true };
const tercera = { id:1, ficha_id:1, equipo_id:3, litros:40 };
const quinta = { id:2, ficha_id:1, equipo_id:5, litros:60 };
const base = { fichas:[ficha], alternativas:[tercera,quinta], anio:2012, anioGuia:2017 };

test('La guía prioriza una pareja verificada y permite cambiarla', () => {
  const r = recomendar(base);
  assert.equal(r.propuesta, tercera);
  assert.deepEqual(r.opciones,[tercera,quinta]);
  assert.equal(recomendar({...base, anio:2019, alternativas:[tercera]}).motivo,'excepcion');
});
test('La transición y varios cilindros no se resuelven arbitrariamente', () => {
  assert.equal(recomendar({...base,anio:2017}).propuesta,null);
  const r = recomendar({...base, alternativas:[tercera,{...tercera,id:4,litros:80},quinta]});
  assert.equal(r.equipo,3);
  assert.equal(r.propuesta,null);
});
test('Con variantes solapadas exige confirmación; sin ficha verificada no cotiza', () => {
  const fichas = [ficha,{...ficha,id:2}];
  assert.equal(recomendar({...base,fichas}).motivo,'variante');
  assert.equal(recomendar({...base,fichas,fichaId:1}).propuesta,tercera);
  assert.equal(recomendar({...base,fichas:[{...ficha,verificada:false}]}).propuesta,null);
});

test('La predicción aceptada preselecciona exactamente el modelo del catálogo', () => {
  const labels = [
    'Toyota Corolla', 'Hyundai Accent', 'Toyota Hiace', 'Suzuki Alto', 'Toyota RAV4',
    'Mazda Familia', 'Suzuki Swift', 'Toyota Vitz', 'Nissan Sunny', 'Suzuki Carry',
  ];
  const modelos = labels.map((value, id) => {
    const [marca, ...rest] = value.split(' ');
    return { id: id + 1, marca, modelo: rest.join(' ') };
  });
  for (const modelo of modelos) {
    assert.equal(encontrarModeloAceptado({ accepted:true, top:[{ label:`${modelo.marca} ${modelo.modelo}` }] }, modelos), modelo);
  }
  assert.equal(encontrarModeloAceptado({ accepted:false, top:[{ label:'Toyota Corolla' }] }, modelos), null);
  assert.equal(encontrarModeloAceptado({ accepted:true, top:[{ label:'__desconocido__' }] }, modelos), null);
  assert.equal(encontrarModeloAceptado({ accepted:true, top:[{ label:'Toyota Aurion' }] }, modelos), null);
});

test('El precio referencial suma los precios comerciales seleccionados', () => {
  assert.equal(calcular(4300,4200,'separado').total,8500);
  assert.equal(calcular(4300,5200,'separado').total,9500);
  assert.equal(calcular(4300,6200,'separado').total,10500);
  assert.equal(calcular(4300,7200,'separado').total,11500);
  assert.equal(calcular(6100,4200,'separado').total,10300);
  assert.equal(calcular(6100,5200,'separado').total,11300);
  assert.equal(calcular(6100,6200,'separado').total,12300);
  assert.equal(calcular(6100,7200,'separado').total,13300);
});

test('Solo propone la mayor capacidad aprobada y deja empates a la persona usuaria', () => {
  const options = [{ id:1, litros:40 }, { id:2, litros:80 }, { id:3, litros:60 }];
  assert.equal(mayorCapacidadAprobada(options), options[1]);
  assert.equal(mayorCapacidadAprobada([{ id:4, litros:80 }, { id:5, litros:80 }]), null);
  assert.equal(mayorCapacidadAprobada([]), null);
});

test('Cualquier modelo con score inferior a 90% se abstiene', () => {
  for (const label of ['Toyota RAV4','Suzuki Alto','Nissan Sunny']) {
    const result = aplicarAbstencionConservadora({accepted:true,top:[{label,score:0.895}]});
    assert.equal(result.accepted,false,label);
    assert.equal(result.abstention_reason,'confianza_menor_90');
    assert.equal(encontrarModeloAceptado(result,[{marca:label.split(' ')[0],modelo:label.split(' ').slice(1).join(' ')}]),null);
  }
  assert.equal(aplicarAbstencionConservadora({accepted:true,top:[{label:'Toyota Corolla',score:0.90}]}).accepted,true);
  assert.equal(aplicarAbstencionConservadora({accepted:false,top:[{label:'Toyota Corolla',score:0.99}]}).accepted,false);
});
