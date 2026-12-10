const toyotaNoahVoxy = [{
  variant: 'Japón, lanzamiento 2022',
  detail: 'Compartimento bajo el piso de 104 L, según equipamiento. Largo y ancho de carga pendientes.',
  source: 'https://global.toyota/en/newsroom/toyota/36614730.html',
}];

const toyotaCorolla = [{
  variant: 'Corolla Axio sedán / Fielder wagon, Japón, lanzamiento híbrido 2013',
  detail: 'Toyota publica 461 L para Axio y 407 L con cinco plazas / 872 L con dos plazas para Fielder. La fuente no indica que estas cifras correspondan a todas las carrocerías o mercados.',
  source: 'https://global.toyota/en/newsroom/toyota/22999517.html',
}, {
  variant: 'Corolla Touring, Japón, generación lanzada en 2019',
  detail: 'La ficha describe una base de carga regulable en dos alturas y configuraciones con asientos abatidos; esa página no publica un volumen en litros.',
  source: 'https://global.toyota/en/newsroom/toyota/29375766.html',
}, {
  variant: 'Corolla, Japón, ficha oficial de lanzamiento de 2000',
  detail: 'Toyota describe espacio para cuatro bolsas de golf, sin publicar un volumen de maletera en litros en esa fuente.',
  source: 'https://global.toyota/en/detail/12669086',
}];

const toyotaHiace = [{
  variant: 'Hiace Van, Japón, generación 2004; DX, 3 plazas, carrocería larga, ancho estándar y techo estándar',
  detail: 'Dimensiones interiores de carga publicadas: largo 3.000 mm, ancho entre pasos de rueda 1.120 mm y ancho entre rieles 1.355 mm. Corresponden a esa configuración comercial, no a Wagon o Commuter.',
  source: 'https://global.toyota/jp/newsroom/toyota/33223241.html',
}, {
  variant: 'Hiace Quick Delivery N-LH24HV-QDLT, Japón, 1982; carrocería especial de reparto',
  detail: 'Compartimento de carga: 2.290 × 1.510 × 1.735 mm según Toyota. No corresponde a una Hiace de pasajeros ni a todas las furgonetas.',
  source: 'https://global.toyota/en/detail/7756412',
}];

const hyundaiAccent = [{
  variant: 'Accent, folleto internacional, 2014',
  detail: 'Capacidad de equipaje publicada: 389 L SAE. El estándar y el mercado difieren de otras fichas.',
  source: 'https://www.hyundai.com/content/dam/hyundai/ww/en/images/footer/downloads/cars/e-brochure/accent-ebrochure-2014.pdf',
}, {
  variant: 'Accent HC, folleto internacional, 2018',
  detail: 'Capacidad del maletero publicada: 387 L SAE.',
  source: 'https://org1.hyundai.com/content/dam/hyundai/ww/en/images/footer/downloads/cars/e-brochure/accent-ebrochure-2018.pdf',
}, {
  variant: 'Accent HCi, manual técnico Hyundai, configuración de mercado 2018',
  detail: 'El manual publica 480 L VDA para esa configuración. No comparar directamente con cifras SAE ni asumir que aplica a todos los mercados.',
  source: 'https://www.hyundai.com/content/dam/hyundai/bh/en/data/marketing/manual/accent/2019/Accent-HCi-Gen-2018.pdf',
}];

const mazdaFamilia = [{
  variant: 'Mazda Familia, novena generación, Japón, lanzamiento 1998',
  detail: 'Sedán: capacidad máxima 416 L VDA. S-Wagon: 366 L; los asientos traseros se deslizan hasta 160 mm en tracción delantera y 120 mm en 4WD.',
  source: 'https://newsroom.mazda.com/en/publicity/release/1998/9806/980609.1.html',
}];

const nissanSunny = [{
  variant: 'Sunny B11/HB11 1500 SGL Extra, Japón, 1982',
  detail: 'El archivo oficial confirma generación, chasis y carrocería; la página consultada no publica volumen ni medidas de maletera.',
  source: 'https://www.nissan-global.com/EN/HERITAGE_COLLECTION/sunny_1500_sgl_extra.html',
}, {
  variant: 'Sunny B12/FB12 1500 EX Saloon, Japón, 1988',
  detail: 'El archivo oficial confirma la variante sedán; la página consultada no publica volumen ni medidas de maletera.',
  source: 'https://www.nissan-global.com/EN/HERITAGE_COLLECTION/358_sunny_1500_ex_saloon.html',
}, {
  variant: 'Sunny B13/FB13 1500 Super Saloon, Japón, 1993',
  detail: 'El archivo oficial confirma la variante sedán; la página consultada no publica volumen ni medidas de maletera.',
  source: 'https://www.nissan-global.com/EN/HERITAGE_COLLECTION/355_sunny_1500_super_saloon.html',
}];

const suzukiAlto = [{
  variant: 'Suzuki Alto, generación presentada en Japón, 2002',
  detail: 'Capacidad publicada: 177 L VDA con respaldo trasero levantado; 432 L VDA abatido; 725 L medidos desde el piso hasta el techo.',
  source: 'https://www.globalsuzuki.com/globalnews/2002/0305_press4.html',
}, {
  variant: 'Maruti Suzuki Alto, India, generación lanzada en 2022',
  detail: 'Suzuki publica 214 L de espacio para equipaje; la nota no especifica método de medición.',
  source: 'https://www.globalsuzuki.com/globalnews/2022/0822a.html',
}];

const suzukiSwift = [{
  variant: 'Suzuki Swift, Europa, generación lanzada en 2004',
  detail: '213 L VDA con todos los asientos en uso.',
  source: 'https://www.globalsuzuki.com/globalnews/2004/0923_4.html',
}, {
  variant: 'Suzuki Swift, especificación europea lanzada en 2014',
  detail: '254 L medidos con método VDA.',
  source: 'https://www.globalsuzuki.com/globalnews/2014/0304.html',
}, {
  variant: 'Suzuki Swift, cuarta generación, especificación europea 2024',
  detail: '265 L con respaldos levantados, 589 L abatidos y máximo del fabricante de 980 L, según la tabla de Suzuki.',
  source: 'https://www.globalsuzuki.com/pan-europeantestdrive2403/swift/presskit/pdf/swift_pressrelease_en.pdf',
}];

const suzukiCarry = [{
  variant: 'Suzuki Carry pickup, especificación Vietnam, generación presentada en 2019',
  detail: 'Es caja de carga abierta, no maletera. Suzuki publica largo 2.565 mm y ancho 1.660 mm; no se usa esta medida como compatibilidad para un cilindro dentro de cabina.',
  source: 'https://www.globalsuzuki.com/automobile/lineup/carry/',
}];

const toyotaVitz = [{
  variant: 'Toyota Vitz, Japón, manual de usuario 2010',
  detail: 'El manual describe el área de equipaje y varias configuraciones de abatimiento de asientos, pero la fuente consultada no publica litros ni medidas de la maletera.',
  source: 'https://manual.toyota.jp/pdf/vitz/vitz_201012.pdf',
}];

export const referenciasCarga = {
  'Toyota Corolla': toyotaCorolla,
  'Toyota Hiace': toyotaHiace,
  'Toyota Vitz': toyotaVitz,
  'Hyundai Accent': hyundaiAccent,
  'Mazda Familia': mazdaFamilia,
  'Nissan Sunny': nissanSunny,
  'Suzuki Alto': suzukiAlto,
  'Suzuki Swift': suzukiSwift,
  'Suzuki Carry': suzukiCarry,
  'Toyota Noah': toyotaNoahVoxy,
  'Toyota Voxy': toyotaNoahVoxy,
  'Toyota RAV4': [{
    variant: 'Cuarta generación, Reino Unido, ficha de 2018',
    detail: 'Área de carga de 1.025 mm de largo y 1.335 mm de ancho según la ficha.',
    source: 'https://media.toyota.co.uk/wp-content/uploads/sites/5/1547121943180511MRAV4TechnicalSpecifications.pdf',
  }, {
    variant: 'Quinta generación Hybrid, Reino Unido, ficha de 2021',
    detail: 'Altura del área de carga de 1.015 mm. Capacidad de 580 L con los asientos traseros en uso y 1.189 L con los asientos plegados hasta la cubierta.',
    source: 'https://media.toyota.co.uk/wp-content/uploads/sites/5/2021/03/1611678326210126MRAV4TechSpec.pdf',
  }],
};
